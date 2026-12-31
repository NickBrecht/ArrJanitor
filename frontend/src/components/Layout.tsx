import { useEffect, useState, type ReactNode } from 'react'
import { MOCK_MODE } from '../api/setup'
import { useApp } from '../lib/ctx'
import { MODE_LABEL, MODE_TONE } from '../lib/labels'
import { useRouter } from '../lib/ctx'
import { Link } from '../lib/router'
import { Icon, type IconName } from './Icon'
import { ListHolds } from './ListHolds'
import { Badge } from './ui'
import { api } from '../api/endpoints'
import { useApi } from '../lib/useApi'

const NAV: { to: string; label: string; icon: IconName }[] = [
  { to: '/', label: 'Dashboard', icon: 'dashboard' },
  { to: '/candidates', label: 'Candidates', icon: 'queue' },
  { to: '/activity', label: 'Activity', icon: 'activity' },
  { to: '/rules', label: 'Rules', icon: 'rules' },
  { to: '/instances', label: 'Instances', icon: 'server' },
  { to: '/clients', label: 'Download clients', icon: 'download' },
  { to: '/media-servers', label: 'Media servers', icon: 'tv' },
  { to: '/settings', label: 'Settings', icon: 'settings' },
]

export function Logo({ size = 24 }: { size?: number }) {
  return <img src="/logo.png" width={size} height={size} alt="" />
}

export function Layout({ children }: { children: ReactNode }) {
  const version = useApi(() => api.systemStatus(), []).data?.version ?? null
  const { path } = useRouter()
  const { username, logout, mode, dashboard } = useApp()
  const [openAt, setOpenAt] = useState<string | null>(null)
  const open = openAt === path
  const setOpen = (v: boolean) => setOpenAt(v ? path : null)
  const pending = dashboard?.candidate_counts?.pending_approval ?? 0

  useEffect(() => {
    if (!open) return
    document.querySelector<HTMLElement>('#sidebar .nav a')?.focus()
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpenAt(null)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const current = NAV.find((n) => (n.to === '/' ? path === '/' : path.startsWith(n.to) || (n.to === '/candidates' && path === '/automatic')))

  return (
    <div className="shell">
      <a href="#main" className="skip-link">
        Skip to content
      </a>
      {open && <div className="scrim" onClick={() => setOpen(false)} aria-hidden="true" />}
      <aside className={`sidebar${open ? ' open' : ''}`} id="sidebar" aria-label="Main navigation">
        <Link to="/" className="brand">
          <Logo /> ArrJanitor
        </Link>
        <nav>
          <ul className="nav">
            {NAV.map((n) => (
              <li key={n.to}>
                <Link to={n.to} aria-current={current?.to === n.to ? 'page' : undefined}>
                  <Icon name={n.icon} />
                  {n.label}
                  {n.to === '/candidates' && pending > 0 && (
                    <span className="count" aria-label={`${pending} pending approval`}>
                      {pending}
                    </span>
                  )}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <div className="sidebar-foot">
          {mode && (
            <div>
              Mode: <Badge tone={MODE_TONE[mode]}>{MODE_LABEL[mode]}</Badge>
            </div>
          )}
          <div className="row">
            <span className="truncate" style={{ flex: 1 }}>
              {username}
            </span>
            <button type="button" className="btn sm ghost" onClick={() => void logout()}>
              <Icon name="logout" size={14} /> Log out
            </button>
          </div>
          {version && (
            <div className="small muted version" title="ArrJanitor version (from the server)">
              ArrJanitor {version}
            </div>
          )}
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <button type="button" className="btn ghost icon" aria-label="Open navigation" aria-expanded={open} aria-controls="sidebar" onClick={() => setOpen(true)}>
            <Icon name="menu" />
          </button>
          <Link to="/" className="brand">
            <Logo size={20} /> ArrJanitor
          </Link>
          <span className="spacer" />
          {mode && <Badge tone={MODE_TONE[mode]}>{MODE_LABEL[mode]}</Badge>}
        </header>
        {MOCK_MODE && (
          <div className="mock-banner" role="note">
            Development mock data ({MOCK_MODE === 'on' ? 'all endpoints mocked' : 'mock answers only where the server returns 501'}). Nothing here is real.
          </div>
        )}
        <main id="main" className="content" tabIndex={-1}>
          <ListHolds />
          {children}
        </main>
      </div>
    </div>
  )
}
