import { useState, type FormEvent } from 'react'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import { TextField } from '../components/fields'
import { Logo } from '../components/Layout'
import { Callout, Spinner } from '../components/ui'
import { useApp } from '../lib/ctx'

export function AuthPage({ setup }: { setup: boolean }) {
  const { signedIn } = useApp()
  const [token, setToken] = useState('')
  const [username, setUsername] = useState(setup ? 'admin' : '')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fieldErr, setFieldErr] = useState<Record<string, string>>({})

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    const fe: Record<string, string> = {}
    if (setup && !token.trim()) fe.setup_token = 'Paste the setup token from the container log.'
    if (!username.trim()) fe.username = 'Enter a username.'
    if (setup && password.length < 8) fe.password = 'Use at least 8 characters.'
    if (!setup && !password) fe.password = 'Enter your password.'
    if (setup && password !== confirm) fe.confirm = 'The passwords do not match.'
    setFieldErr(fe)
    if (Object.keys(fe).length) return
    setBusy(true)
    try {
      const s = setup ? await api.auth.setup(token.trim(), username.trim(), password) : await api.auth.login(username.trim(), password)
      signedIn(s.username, s.csrf_token)
    } catch (err) {
      const ae = err as ApiError
      if (ae.code === 'rate_limited') setError('Too many failed logins. Wait a few minutes and try again.')
      else if (ae.code === 'setup_token_invalid') setFieldErr({ setup_token: 'This setup token is not valid. Copy it again from the latest container log; it changes when the container restarts.' })
      else if (ae.code === 'unauthorized') setError('Wrong username or password.')
      else if (ae.code === 'validation_error') setFieldErr(ae.fieldErrors())
      else setError(ae.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={submit} noValidate aria-labelledby="auth-title">
        <div className="brand">
          <Logo size={28} /> ArrJanitor
        </div>
        <h1 id="auth-title">{setup ? 'Welcome! Create the admin account' : 'Log in'}</h1>
        <p className="lead small">
          {setup
            ? 'This account protects the web UI. ArrJanitor starts in report-only mode, so nothing is removed until you change the mode in Settings.'
            : 'Sign in to manage superseded torrents.'}
        </p>
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="form">
          {setup && (
            <TextField
              label="Setup token"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              error={fieldErr.setup_token}
              autoFocus
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              maxLength={128}
              help={
                <>
                  Proves you run this server. It is printed in the container log as <code>Setup token: …</code> each time ArrJanitor starts (Unraid: Docker tab → ArrJanitor icon → Logs; or <code>docker logs arrjanitor</code>). It is also saved in <code>setup-token</code> in the config folder until setup is done.
                </>
              }
            />
          )}
          <TextField label="Username" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" error={fieldErr.username} autoFocus={!setup} autoCapitalize="none" maxLength={64} />
          <TextField label="Password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={setup ? 'new-password' : 'current-password'} error={fieldErr.password} help={setup ? 'At least 8 characters.' : undefined} maxLength={256} />
          {setup && <TextField label="Confirm password" type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="new-password" error={fieldErr.confirm} maxLength={256} />}
          <button type="submit" className="btn primary" disabled={busy}>
            {busy && <Spinner small />} {setup ? 'Create account' : 'Log in'}
          </button>
        </div>
      </form>
    </div>
  )
}
