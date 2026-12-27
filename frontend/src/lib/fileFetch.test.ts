import { describe, expect, it } from 'vitest'
import { torrentsPerScan, validateFileFetch } from './fileFetch'
import { candidateHeadline, indexingText } from './labels'
import type { Candidate } from '../api/types'

describe('file-list indexing settings', () => {
  it('accepts the defaults and the limits', () => {
    expect(validateFileFetch({ file_fetch_batch_size: 100, file_fetch_pause_ms: 250, file_fetch_max_batches: 10 })).toEqual({})
    expect(validateFileFetch({ file_fetch_batch_size: 1, file_fetch_pause_ms: 0, file_fetch_max_batches: 1000 })).toEqual({})
  })
  it('rejects out-of-range, fractional and empty values per field', () => {
    const e = validateFileFetch({ file_fetch_batch_size: 101, file_fetch_pause_ms: 1.5, file_fetch_max_batches: null })
    expect(Object.keys(e).sort()).toEqual(['file_fetch_batch_size', 'file_fetch_max_batches', 'file_fetch_pause_ms'])
    expect(e.file_fetch_batch_size).toMatch(/1 to 100/)
  })
  it('estimates torrents per scan', () => {
    expect(torrentsPerScan({ file_fetch_batch_size: 50, file_fetch_pause_ms: 0, file_fetch_max_batches: 4 })).toBe(200)
    expect(torrentsPerScan({ file_fetch_batch_size: null, file_fetch_pause_ms: 0, file_fetch_max_batches: 4 })).toBeNull()
  })
})

describe('indexing wording', () => {
  it('uses the agreed sentence with thousands separators', () => {
    const t = indexingText('qBittorrent', 2000, 5218)
    expect(t).toMatch(/^Indexing file lists for qBittorrent: 2.000 of 5.218 torrents\. Torrents are not deleted until indexing is complete; this takes a few scans on large clients\.$/)
  })
  it('labels candidates deferred by indexing', () => {
    const c = { media_server_checks: [], reasons: [{ code: 'file_lists_incomplete', message: 'still indexing' }] } as unknown as Candidate
    expect(candidateHeadline(c)).toBe('Waiting for file-list indexing')
    expect(candidateHeadline({ ...c, reasons: [] })).toBeNull()
  })
})
