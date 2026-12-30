import { describe, expect, it } from 'vitest'
import type { ForceItem, ForcePreview, Listing, ListingVerdict } from '../api/types'
import { worseThan } from './advance'
import { pendingRevocation, revocationText } from './approvalScope'
import { ABSENT_MEANS, AUTO_HELP, evidence, isTcp, logStatusText, PAIR_HELP, PROTOCOLS, rareText, seedersText, whatIsSent } from './evidence'
import { EVENT_LABEL, MAKING_SURE, REASON_LABEL, runSummary, statusHelp, statusLabel } from './labels'

const listing = (verdicts: ListingVerdict[], over: Partial<Listing> = {}): Listing => ({ checks: verdicts.map((verdict, i) => ({ checked_at: `2026-12-2${9 - i}T10:00:00Z`, verdict, cause: null, indexer_name: 'Site', message: 'm' })), contradicts: false, next_check_at: null, ...over })
const ev = (v: ListingVerdict[], over = {}) => evidence({ listing: listing(v, over), reasons: [] })

describe('what the site of the tracker shows', () => {
  it('"not found" is support, never proof', () => {
    const e = ev(['absent', 'no_answer', 'absent'])!
    expect(e).toEqual({ tone: 'info', title: 'Not found on the site, 2 times.', text: ABSENT_MEANS })
    expect(ABSENT_MEANS).toMatch(/supports what the tracker says\. It is no proof/)
    expect(ev(['absent'])!.title).toBe('Not found on the site.')
  })
  it('"still listed" is an alarm that explains the hold', () => {
    const e = ev(['listed', 'absent'], { contradicts: true })!
    expect(e.tone).toBe('danger')
    expect(e.title + e.text).toMatch(/^Still listed on the tracker's site\..*One of them is wrong\. From the next scan on, ArrJanitor holds the torrent back/)
    expect(evidence({ listing: listing(['listed'], { contradicts: true }), reasons: [{ code: 'unregistered_still_listed', message: '' }] })!.text).toMatch(/wrong\. ArrJanitor holds the torrent back/)
  })
  it('an old "listed" no longer holds, and says so', () => {
    expect(ev(['listed'])).toMatchObject({ tone: 'warn', text: expect.stringContaining('too old to hold the torrent back') })
  })
  it('perhaps, no answer, and nothing looked up', () => {
    expect(ev(['maybe_listed', 'absent'])!.title).toBe('Perhaps still on the site.')
    expect(ev(['no_answer'])!.text).toMatch(/says nothing about the torrent/)
    expect(ev([])).toBeNull()
    expect(evidence({ listing: null, reasons: [] })).toBeNull()
  })
  it('an answer after a "no answer" still counts', () => {
    expect(ev(['no_answer', 'absent'])!.title).toBe('Not found on the site.')
  })
})

describe('rare torrents', () => {
  it('always say that the number includes the owner', () => {
    expect(seedersText(1)).toBe('1 seeder including you')
    expect(seedersText(null)).toBe('number of seeders not known')
    expect(rareText({ rare: true, seeders: 2 })).toMatch(/^Only 2 seeders including you\./)
    expect(rareText({ rare: true, seeders: null })).toMatch(/does not know how many others/)
    expect(rareText({ rare: false, seeders: 1 })).toBeNull()
  })
  it('that became rare is worse than what was confirmed', () => {
    const item = (over: Partial<ForceItem>) => ({ candidate_id: 1, name: 'T1', blockers: [], overrides: [], not_included: [], bytes_freed: 0, unaccounted_files: 0, rare: false, ...over }) as unknown as ForceItem
    const pv = (x: ForceItem) => ({ items: [x] }) as unknown as ForcePreview
    expect(worseThan(pv(item({})), pv(item({ rare: true, seeders: 2 })))).toEqual(['T1: it is rare now: 2 seeders including you'])
  })
})

describe('an unregistered torrent does not wait for seeding', () => {
  it('has another word for the status and says why it waits', () => {
    expect(statusLabel('waiting', 'unregistered')).toBe('Making sure')
    expect(statusLabel('waiting')).toBe('Waiting')
    expect(statusHelp('waiting', 'manual', 'unregistered')).toBe(MAKING_SURE)
    expect(MAKING_SURE).toMatch(/^You owe no seeding for it\. .*outage/)
  })
})

describe('approvals withdrawn for new causes', () => {
  it.each([['became_rare', /few seeders now/], ['still_listed', /site still lists/]])('%s', (cause, words) => {
    const r = { at: '2026-12-29T10:00:00Z', cause, in_advance: false, message: '', from_action: 'remove_keep_data' as const, to_action: null }
    expect(revocationText(r)).toMatch(words)
    expect(pendingRevocation({ status: 'waiting', approval_revoked: r })).toBe(r)
  })
})

describe('logging', () => {
  it('says exactly what is sent, with and without names', () => {
    expect(whatIsSent(false)).toMatch(/Not sent: torrent names and hashes, titles, search texts and tracker messages\. Never sent: passwords, keys/)
    expect(whatIsSent(true)).toMatch(/and also torrent names and hashes, titles, search texts and tracker messages\. Never sent/)
    expect(whatIsSent(true)).not.toMatch(/Not sent/)
  })
  it('counts, protocols', () => {
    expect(logStatusText({ queued: 212, sent: 1284, dropped: 37, last_sent_at: null, last_error: null, last_error_at: null })).toBe('1,284 sent since the start, 212 waiting, 37 lost')
    expect(PROTOCOLS.map((p) => [p.value, isTcp(p.value)])).toEqual([['gelf_udp', false], ['gelf_tcp', true], ['syslog_udp', false], ['syslog_tcp', true]])
  })
})

describe('labels', () => {
  it('cover the new codes', () => {
    expect(REASON_LABEL.unregistered_still_listed).toBe('Still listed on the site')
    expect([EVENT_LABEL.listing_contradiction, EVENT_LABEL.would_remove]).toEqual(['Site and tracker disagree', 'Would have been removed'])
    expect(PAIR_HELP.suggested).toMatch(/Not used until you confirm it/)
    expect(AUTO_HELP.show_only).toMatch(/Nothing is removed by this/)
    const run = { failures: [], stats: { evaluated: true, torrents_seen: 9, arr_grabbed: 8, superseded: 1, eligible: 0, waiting: 0, would_remove: 2 } } as never
    expect(runSummary(run)).toMatch(/2 would have been removed automatically/)
  })
  it('never call "not found" a proof', () => {
    expect(REASON_LABEL.listing_absent).toBe('Not found on the site')
  })
})
