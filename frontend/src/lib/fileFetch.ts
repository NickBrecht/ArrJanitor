/** Limits and defaults of the file-list indexing settings (SPEC 4.4, API 2fab90b). */
export const FILE_FETCH = {
  file_fetch_batch_size: { min: 1, max: 100, def: 100 },
  file_fetch_pause_ms: { min: 0, max: 10000, def: 250 },
  file_fetch_max_batches: { min: 1, max: 1000, def: 10 },
} as const
export type FileFetchKey = keyof typeof FILE_FETCH
export type FileFetchValues = Record<FileFetchKey, number | null>

export function validateFileFetch(v: FileFetchValues): Partial<Record<FileFetchKey, string>> {
  const out: Partial<Record<FileFetchKey, string>> = {}
  for (const k of Object.keys(FILE_FETCH) as FileFetchKey[]) {
    const { min, max } = FILE_FETCH[k]
    const n = v[k]
    if (n === null || !Number.isInteger(n) || n < min || n > max) out[k] = `A whole number from ${min} to ${max.toLocaleString()}.`
  }
  return out
}

/** Torrents one scan can index at most while indexing is still running. */
export function torrentsPerScan(v: FileFetchValues): number | null {
  return v.file_fetch_batch_size && v.file_fetch_max_batches ? v.file_fetch_batch_size * v.file_fetch_max_batches : null
}
