// Auth + app-wide state (mode, dashboard summary) shared by the shell and pages.
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { onUnauthorized, setCsrfToken, type ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Dashboard, Mode } from '../api/types'
import { AppContext, type AuthStatus } from './ctx'

export function AppProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>('loading')
  const [username, setUsername] = useState<string | null>(null)
  const [authError, setAuthError] = useState<ApiError | null>(null)
  const [dashboard, setDashboard] = useState<Dashboard | null>(null)
  const [mode, setMode] = useState<Mode | null>(null)

  const load = useCallback(() => {
    api.auth.state().then(
      (s) => {
        setCsrfToken(s.csrf_token)
        setUsername(s.username ?? null)
        setStatus(s.setup_required ? 'setup' : s.authenticated ? 'in' : 'login')
      },
      (e: ApiError) => {
        setAuthError(e)
        setStatus('error')
      },
    )
  }, [])
  const recheck = useCallback(() => {
    setStatus('loading')
    load()
  }, [load])

  useEffect(() => {
    load()
    onUnauthorized((code) => {
      setCsrfToken(null)
      setStatus(code === 'setup_required' ? 'setup' : 'login')
    })
    return () => onUnauthorized(null)
  }, [load])

  const refreshDashboard = useCallback(() => {
    api.dashboard().then(
      (d) => {
        setDashboard(d)
        setMode(d.mode)
      },
      // Dashboard may not be implemented yet; fall back to settings for the mode.
      () => api.settings.get().then((s) => setMode(s.mode), () => undefined),
    )
  }, [])

  useEffect(() => {
    if (status !== 'in') return
    const first = window.setTimeout(refreshDashboard, 0)
    const id = window.setInterval(refreshDashboard, 30_000)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(id)
    }
  }, [status, refreshDashboard])

  const signedIn = useCallback((u: string, csrf: string) => {
    setCsrfToken(csrf)
    setUsername(u)
    setStatus('in')
  }, [])

  const logout = useCallback(async () => {
    try {
      await api.auth.logout()
    } finally {
      setCsrfToken(null)
      setStatus('login')
    }
  }, [])

  return <AppContext.Provider value={{ status, username, authError, recheck, signedIn, logout, mode, dashboard, refreshDashboard }}>{children}</AppContext.Provider>
}
