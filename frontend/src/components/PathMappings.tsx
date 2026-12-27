import { useId } from 'react'
import type { PathMapping } from '../api/types'
import { MAX_MAPPINGS as MAX } from '../lib/pathMappings'
import { Icon } from './Icon'


export function PathMappingsField({ rows, onRows, error }: { rows: PathMapping[]; onRows: (r: PathMapping[]) => void; error?: string }) {
  const id = useId()
  const setRow = (i: number, k: keyof PathMapping, v: string) => onRows(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)))
  return (
    <fieldset className="field" style={{ border: 0, padding: 0, margin: 0 }} aria-describedby={`${id}-help`}>
      <legend className="field-label" style={{ marginBottom: 4, padding: 0 }}>
        Path mappings
      </legend>
      <div className="help" id={`${id}-help`} style={{ marginBottom: 6 }}>
        Only needed when Plex sees your media under a different folder than Sonarr/Radarr do (different container mounts). Each row says: what Plex calls <em>this</em> folder, Sonarr/Radarr call <em>that</em>. Example: Plex shows <code>/data/media/movies/Film (2020)/Film.mkv</code>, Radarr shows <code>/movies/Film (2020)/Film.mkv</code> → map <code>/data/media/movies</code> to <code>/movies</code>.
      </div>
      {rows.length > 0 && (
        <div className="pm-grid">
          <span className="pm-head-sm" aria-hidden="true">
            Each box: Plex path on top, Sonarr/Radarr path below
          </span>
          <span className="pm-head" aria-hidden="true">
            Plex path starts with
          </span>
          <span aria-hidden="true" />
          <span className="pm-head" aria-hidden="true">
            Sonarr/Radarr path starts with
          </span>
          <span aria-hidden="true" />
          {rows.map((r, i) => (
            <div className="pm-row" key={i} role="group" aria-label={`Mapping ${i + 1}`}>
              <input type="text" value={r.server_prefix} onChange={(e) => setRow(i, 'server_prefix', e.target.value)} placeholder="/data/media" aria-label={`Mapping ${i + 1}: Plex path`} spellCheck={false} autoCapitalize="none" maxLength={1024} aria-invalid={error ? true : undefined} />
              <span className="pm-arrow" aria-hidden="true">
                →
              </span>
              <input type="text" value={r.arr_prefix} onChange={(e) => setRow(i, 'arr_prefix', e.target.value)} placeholder="/media" aria-label={`Mapping ${i + 1}: Sonarr/Radarr path`} spellCheck={false} autoCapitalize="none" maxLength={1024} aria-invalid={error ? true : undefined} />
              <button type="button" className="btn icon" onClick={() => onRows(rows.filter((_, j) => j !== i))} aria-label={`Remove mapping ${i + 1}`} title="Remove">
                <Icon name="trash" size={14} />
              </button>
            </div>
          ))}
        </div>
      )}
      {error && <span className="error">{error}</span>}
      <div>
        <button type="button" className="btn sm" onClick={() => onRows([...rows, { server_prefix: '', arr_prefix: '' }])} disabled={rows.length >= MAX}>
          <Icon name="plus" size={14} /> Add mapping
        </button>
      </div>
    </fieldset>
  )
}
