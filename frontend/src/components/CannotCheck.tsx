// SPEC 5.9: a tracker whose site cannot be checked.
import type { Pair } from '../api/types'
import { formatDayTime } from '../lib/format'
import { Link } from '../lib/router'
import { CANNOT_CHECK, CANNOT_CHECK_NOW, CANNOT_CHECK_TEXT, whyNot } from '../lib/uncheckable'
import { Badge, Callout } from './ui'

export function CannotCheckBadge() {
  return <Badge tone="warn">{CANNOT_CHECK}</Badge>
}

/** `before`: an answer from when the search still worked is shown, too. */
export function CannotCheckNote({ p, before, named, settings = true }: { p: Pair; before?: boolean; named?: boolean; settings?: boolean }) {
  return (
    <Callout tone="warn" title={named ? `${CANNOT_CHECK}: ${p.tracker_host}.` : `${CANNOT_CHECK}.`}>
      {before ? CANNOT_CHECK_NOW : CANNOT_CHECK_TEXT}
      <div className="small">
        {whyNot(p)}
        {p.failing_since && ` Not working since ${formatDayTime(p.failing_since)}.`} {settings && <Link to="/settings?tab=prowlarr">Settings</Link>}
      </div>
    </Callout>
  )
}
