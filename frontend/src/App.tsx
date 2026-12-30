import { Layout } from './components/Layout'
import { Empty, ErrorState, Loading } from './components/ui'
import { useApp } from './lib/ctx'
import { useRouter } from './lib/ctx'
import { Link } from './lib/router'
import { ActivityPage } from './pages/Activity'
import { AutomaticPage } from './pages/Automatic'
import { AuthPage } from './pages/Auth'
import { CandidatesPage } from './pages/Candidates'
import { DashboardPage } from './pages/Dashboard'
import { ClientsPage, InstancesPage, MediaServersPage } from './pages/Sources'
import { RulesPage } from './pages/Rules'
import { SettingsPage } from './pages/Settings'
import { useEffect } from 'react'

const TITLES: Record<string, string> = {
  '/': 'Dashboard',
  '/candidates': 'Candidates',
  '/activity': 'Activity',
  '/automatic': 'Would have been removed',
  '/rules': 'Rules',
  '/instances': 'Instances',
  '/clients': 'Download clients',
  '/media-servers': 'Media servers',
  '/settings': 'Settings',
}

function Routes() {
  const { path } = useRouter()
  useEffect(() => {
    document.title = `${TITLES[path] ?? 'Not found'} - ArrJanitor`
  }, [path])
  switch (path) {
    case '/':
      return <DashboardPage />
    case '/candidates':
      return <CandidatesPage />
    case '/activity':
      return <ActivityPage />
    case '/automatic':
      return <AutomaticPage />
    case '/rules':
      return <RulesPage />
    case '/instances':
      return <InstancesPage />
    case '/clients':
      return <ClientsPage />
    case '/media-servers':
      return <MediaServersPage />
    case '/settings':
      return <SettingsPage />
    default:
      return (
        <Empty icon="alert" title="Page not found" action={<Link to="/">Go to the dashboard</Link>}>
          There is nothing at {path}.
        </Empty>
      )
  }
}

export default function App() {
  const { status, authError, recheck } = useApp()
  if (status === 'loading') return <Loading label="Connecting to ArrJanitor…" />
  if (status === 'error' && authError)
    return (
      <div className="auth-page">
        <ErrorState error={authError} onRetry={recheck} title="Cannot reach ArrJanitor" />
      </div>
    )
  if (status === 'setup' || status === 'login') return <AuthPage setup={status === 'setup'} />
  return (
    <Layout>
      <Routes />
    </Layout>
  )
}
