// SPEC 5.9: what the tracker's own site shows, in plain words. Support for the tracker's message, never proof.
import type { Candidate, Pair } from '../api/types'
import { evidence, VERDICT_LABEL, VERDICT_TONE } from '../lib/evidence'
import { formatDate, formatRelative } from '../lib/format'
import { CannotCheckNote } from './CannotCheck'
import { Badge, Callout } from './ui'

/** `blind`: the site of this tracker cannot be checked. A torrent that was found there is proof all the same. */
export function ListingInfo({ c, blind }: { c: Pick<Candidate, 'listing' | 'reasons'>; blind?: Pair }) {
  const e = evidence(c)
  if (!c.listing || !e) return null
  return (
    <section className="listing">
      <h3 className="section-title">What the tracker's site shows</h3>
      {(!blind || e.tone !== 'muted') && (
        <Callout tone={e.tone} title={e.title}>
          {e.text}
        </Callout>
      )}
      {blind && (e.tone === 'muted' || e.tone === 'info') && <CannotCheckNote p={blind} before={e.tone === 'info'} />}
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
