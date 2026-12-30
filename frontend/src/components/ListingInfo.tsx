// SPEC 5.9: what the tracker's own site shows, in plain words. Support for the tracker's message, never proof.
import type { Candidate } from '../api/types'
import { evidence, VERDICT_LABEL, VERDICT_TONE } from '../lib/evidence'
import { formatDate, formatRelative } from '../lib/format'
import { Badge, Callout } from './ui'

export function ListingInfo({ c }: { c: Pick<Candidate, 'listing' | 'reasons'> }) {
  const e = evidence(c)
  if (!c.listing || !e) return null
  return (
    <section className="listing">
      <h3 className="section-title">What the tracker's site shows</h3>
      <Callout tone={e.tone} title={e.title}>
        {e.text}
      </Callout>
      <ul className="listing-checks">
        {c.listing.checks.map((x) => (
          <li key={x.checked_at}>
            <Badge tone={VERDICT_TONE[x.verdict]}>{VERDICT_LABEL[x.verdict]}</Badge>
            <span>
              {x.message}
              <span className="small muted" title={formatDate(x.checked_at)}>
                {' '}
                {x.indexer_name}, {formatRelative(x.checked_at)}
              </span>
            </span>
          </li>
        ))}
      </ul>
      {c.listing.next_check_at && <p className="small muted">Looked up again about {formatDate(c.listing.next_check_at)}.</p>}
    </section>
  )
}
