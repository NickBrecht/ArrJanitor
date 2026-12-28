import { Fragment, type ReactNode } from 'react'
import type { ApiError } from '../api/client'
import { CROSS_SEED_BADGE_HELP, PLEX_HELP, type Tone } from '../lib/labels'
import { UNREGISTERED_BADGE_HELP } from '../lib/unregistered'
import { Icon, type IconName } from './Icon'

export function Badge({ tone = 'muted', children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span className={`badge tone-${tone}`} title={title}>
      {children}
    </span>
  )
}

export function PageHead({ title, sub, children }: { title: string; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="page-head">
      <h1>{title}</h1>
      {children && <div className="toolbar">{children}</div>}
      {sub && <div className="sub">{sub}</div>}
    </div>
  )
}

export function Panel({ title, actions, children, bodyless }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; bodyless?: boolean }) {
  return (
    <section className="panel">
      {(title || actions) && (
        <div className="panel-head">
          {typeof title === 'string' ? <h2>{title}</h2> : title}
          {actions}
        </div>
      )}
      {bodyless ? children : <div className="panel-body">{children}</div>}
    </section>
  )
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="state" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>{label}</span>
    </div>
  )
}

export function Empty({ icon = 'inbox', title, children, action }: { icon?: IconName; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="state">
      <Icon name={icon} size={36} />
      <h2>{title}</h2>
      {children && <p>{children}</p>}
      {action}
    </div>
  )
}

export function ErrorState({ error, onRetry, title = 'Could not load this' }: { error: ApiError | Error; onRetry?: () => void; title?: string }) {
  const notImpl = 'code' in error && error.code === 'not_implemented'
  if ('code' in error && error.code === 'invalid_host') title = 'Host name not allowed'
  return (
    <div className="state error" role="alert">
      <Icon name="alert" size={36} />
      <h2>{notImpl ? 'Not available yet' : title}</h2>
      <p>{notImpl ? 'The server does not implement this endpoint yet (HTTP 501).' : error.message}</p>
      {onRetry && (
        <button type="button" className="btn" onClick={onRetry}>
          <Icon name="refresh" size={16} /> Try again
        </button>
      )}
    </div>
  )
}

/** Renders loading / error / children for a query, keeping stale data visible while refetching. */
export function QueryView<T>({
  q,
  children,
  loadingLabel,
}: {
  q: { data: T | undefined; error: ApiError | null; loading: boolean; reload: () => void }
  children: (data: T) => ReactNode
  loadingLabel?: string
}) {
  if (q.data === undefined) {
    if (q.error) return <ErrorState error={q.error} onRetry={q.reload} />
    return <Loading label={loadingLabel} />
  }
  return (
    <>
      {q.error && (
        <Callout tone="danger" title="Refresh failed">
          {q.error.message}{' '}
          <button type="button" className="btn sm" onClick={q.reload}>
            Retry
          </button>
        </Callout>
      )}
      {children(q.data)}
    </>
  )
}

export function Callout({ tone = 'info', title, children }: { tone?: Tone; title?: ReactNode; children?: ReactNode }) {
  const icon: IconName = tone === 'ok' ? 'check_circle' : tone === 'info' ? 'info' : 'alert'
  return (
    <div className={`callout tone-${tone}`} role={tone === 'danger' ? 'alert' : undefined}>
      <Icon name={icon} />
      <div>
        {title && <strong>{title}</strong>}
        {title && children ? ' ' : null}
        {children}
      </div>
    </div>
  )
}

export function Spinner({ small }: { small?: boolean }) {
  return <span className={`spinner${small ? ' sm' : ''}`} aria-hidden="true" />
}

export function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1
  const to = Math.min(total, page * pageSize)
  return (
    <nav className="pager" aria-label="Pagination">
      <span>
        {from}–{to} of {total}
      </span>
      <div className="toolbar">
        <button type="button" className="btn sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          <Icon name="chevronLeft" size={14} /> Previous
        </button>
        <span aria-live="polite">
          Page {page} of {pages}
        </span>
        <button type="button" className="btn sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          Next <Icon name="chevronRight" size={14} />
        </button>
      </div>
    </nav>
  )
}

export function StatusDot({ tone, label }: { tone: 'ok' | 'warn' | 'danger' | 'muted' | 'info'; label: string }) {
  return (
    <span className="row" style={{ gap: 6, flexWrap: 'nowrap' }}>
      <span className={`dot ${tone}`} aria-hidden="true" />
      <span>{label}</span>
    </span>
  )
}

/** Release names ("Show.S01E02.2160p.WEB-DL-GRP") wrap after dots and dashes instead of mid-word. */
export function Breakable({ text }: { text: string }) {
  const parts = text.split(/(?<=[._-])/)
  return (
    <>
      {parts.map((p, i) => (
        <Fragment key={i}>
          {p}
          {i < parts.length - 1 && <wbr />}
        </Fragment>
      ))}
    </>
  )
}

export function PlexHelpLinks() {
  return (
    <span className="small">
      Plex help:{' '}
      <a href={PLEX_HELP.trash} target="_blank" rel="noopener noreferrer">
        Emptying library trash
      </a>
      {' · '}
      <a href={PLEX_HELP.scan} target="_blank" rel="noopener noreferrer">
        Scanning vs. refreshing a library
      </a>
    </span>
  )
}

/** SPEC 5.6: a torrent Sonarr/Radarr did not grab whose files match arr-grabbed torrents. */
export function CrossSeedBadge() {
  return (
    <>
      {' '}
      <Badge tone="info" title={CROSS_SEED_BADGE_HELP}>
        Cross-seed
      </Badge>
    </>
  )
}

/** SPEC 5.7: the tracker has deleted this torrent. */
export function UnregisteredBadge() {
  return (
    <>
      {' '}
      <Badge tone="warn" title={UNREGISTERED_BADGE_HELP}>
        Unregistered
      </Badge>
    </>
  )
}
