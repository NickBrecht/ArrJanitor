// SPEC 6.7: the daily check removes what was approved in advance.
import type { DailyCheck } from '../api/types'
import { Callout } from '../components/ui'
import { dailyCheckOff, dueLines, otherZone } from '../lib/advance'
import { formatDate, formatRelative } from '../lib/format'
import { Link } from '../lib/router'

/** Next check, what it will remove and what follows later. `joined`: part of the daily full scan, whose times are shown there. */
export function DailyCheckStatus({ d, link = true, joined = false }: { d: DailyCheck; link?: boolean; joined?: boolean }) {
  const total = d.approved_ready + d.approved_waiting
  if (!d.enabled) return <Callout tone="warn">{dailyCheckOff(d)}</Callout>
  return (
    <div className="daily-check">
      {joined ? (
        d.next_at && otherZone(d.next_at, d.timezone) && <div className="muted small">On the server the full scan is at {d.time} ({d.timezone}).</div>
      ) : (
      <div>
        {d.next_at ? (
          <>
            Next: <strong>{formatDate(d.next_at)}</strong> <span className="muted">({formatRelative(d.next_at)})</span>
            {otherZone(d.next_at, d.timezone) && <div className="muted small">That is your time. On the server it is {d.time} ({d.timezone}).</div>}
          </>
        ) : (
          'No next check: scheduled work is switched off on this server.'
        )}
      </div>
      )}
      {total === 0 ? (
        <div className="muted">{joined ? 'Nothing is approved in advance.' : 'Nothing is approved in advance, so it has nothing to do.'}</div>
      ) : (
        dueLines(d).map((t) => <div key={t}>{t}</div>)
      )}
      {d.due_next > d.runs_next && (
        <div className="muted small">
          The limit protects you from removing too much at once. Change it under <Link to="/rules">Rules, Global safety</Link>.
        </div>
      )}
      {link && total > 0 && (
        <div>
          <Link to="/candidates?advance=1">Show what is approved in advance</Link>
        </div>
      )}
      {d.last_at && (
        <div className="muted small" title={formatDate(d.last_at)}>
          {joined ? 'What you approved in advance' : 'Last check'}{joined ? ', last time' : ` ${formatRelative(d.last_at)}`}: {d.last_result}
        </div>
      )}
    </div>
  )
}
