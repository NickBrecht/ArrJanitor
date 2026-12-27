import type { PathMapping } from '../api/types'

export const MAX_MAPPINGS = 20

/** Drops blank rows and trailing slashes (except a bare "/"). */
export function cleanMappings(rows: PathMapping[]): PathMapping[] {
  const trim = (p: string) => (p.trim().length > 1 ? p.trim().replace(/\/+$/, '') : p.trim())
  return rows.map((r) => ({ server_prefix: trim(r.server_prefix), arr_prefix: trim(r.arr_prefix) })).filter((r) => r.server_prefix || r.arr_prefix)
}

/** Returns an error message, or null when the rows are acceptable to the API (absolute paths, max 20). */
export function validateMappings(rows: PathMapping[]): string | null {
  const rs = cleanMappings(rows)
  if (rs.length > MAX_MAPPINGS) return `At most ${MAX_MAPPINGS} mappings.`
  for (const r of rs) {
    if (!r.server_prefix || !r.arr_prefix) return 'Fill in both sides of every mapping, or remove the row.'
    if (!r.server_prefix.startsWith('/') || !r.arr_prefix.startsWith('/')) return 'Paths must be absolute (start with /).'
  }
  return null
}
