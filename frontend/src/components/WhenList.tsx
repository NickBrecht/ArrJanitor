import { useState } from 'react'
import type { Candidate } from '../api/types'
import { readyText } from '../lib/advance'
import { formatBytes } from '../lib/format'
import { ACTION_LABEL } from '../lib/labels'

/** Torrents in an approval, with what happens to each and, for later ones, when. */
export function WhenList({ items, when }: { items: Candidate[]; when?: boolean }) {
  const [now] = useState(() => Date.now())
  return (
    <ul className="approve-items">
      {items.map((c) => (
        <li key={c.id}>
          <span className="name">{c.name}</span>
          <span className={`small ${c.delete_data ? 'text-danger' : 'muted'}`}>
            {c.planned_action ? ACTION_LABEL[c.planned_action] : 'No action'} · {formatBytes(c.size_bytes)}
          </span>
          {when && <span className="small muted">{readyText(c, now)}</span>}
        </li>
      ))}
    </ul>
  )
}
