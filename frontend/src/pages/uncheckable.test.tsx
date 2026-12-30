import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/endpoints'
import type { Candidate, Dashboard, Pair, Prowlarr, Settings, TrackerHealth } from '../api/types'
import { FeedbackProvider } from '../components/feedback'
import { ListingInfo } from '../components/ListingInfo'
import { AppContext, type AppCtx } from '../lib/ctx'
import { RouterProvider } from '../lib/router'
import { affectedTrackers, CANNOT_CHECK_TEXT, uncheckable, whyNot } from '../lib/uncheckable'
import { render } from '../test/render'
import { AutomaticPage } from './Automatic'
import { CandidatesPage } from './Candidates'
import { PairList } from './Prowlarr'
import { TrackerTable } from './Unregistered'

const H = 'a.example'
const at = (h: number) => new Date(Date.now() + h * 3_600_000).toISOString()
const pair = (over: Partial<Pair> = {}): Pair => ({ tracker_host: H, torrents: 12, indexer_id: 1, indexer_name: 'Site A', state: 'confirmed', cannot_check: true, failing_since: at(-96), problem: "cannot be checked: on 4 days in a row none of the working torrents that were looked for (8 so far) was found on 'Site A'. Is this the right site for the tracker?", last_checked_at: null, ...over })
const check = (verdict: string, cause: string | null, h = 1) => ({ checked_at: at(-h), verdict, cause, indexer_name: 'Site A', message: 'm' })
const listing = (...checks: ReturnType<typeof check>[]) => ({ checks, contradicts: checks[0].verdict === 'listed', next_check_at: null })
const cand = (l: object | null) => ({ id: 1, name: 'T1', client_name: 'Deluge', kind: 'unregistered', status: 'pending_approval', planned_action: 'remove_keep_data', size_bytes: 1, reclaimable_bytes: 0, superseded_at: at(-90), eligible_at: null, unaccounted_files: 0, rare: false, seeders: null, tracker_host: H, unmet: [], reasons: [], media: [], media_server_checks: [], shares_data_with: [], shares_data_with_other_clients: [], possible_linked_copies: [], data_group: [], approval: null, advance_approval: null, approval_revoked: null, listing: l, auto_removal: { ready: false, reasons: [{ code: 'auto_not_confirmed', message: 'So far not yet.' }], message: '', since: null }, unregistered: { tracker_host: H, message: 'Unregistered torrent', since: at(-90), scans: 80, required_scans: 3, confirmed_from: at(-40), data_choice: 'keep', delete_data_chosen: null } }) as unknown as Candidate
const wrap = (ui: React.ReactNode) => render(<RouterProvider><AppContext.Provider value={{ mode: 'manual', dashboard: { candidate_counts: {}, unregistered_counts: {}, tracker_holds: [], client_list_holds: [] } as unknown as Dashboard, refreshDashboard: () => undefined } as AppCtx}><FeedbackProvider>{ui}</FeedbackProvider></AppContext.Provider></RouterProvider>)
const settle = async () => { for (let i = 0; i < 4; i++) await act(async () => { await new Promise((r) => setTimeout(r, 0)) }) }

let pairs: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  vi.spyOn(api.prowlarr, 'get').mockResolvedValue({ enabled: true } as Prowlarr)
  pairs = vi.spyOn(api.prowlarr, 'pairs').mockResolvedValue([pair(), pair({ tracker_host: 'b.example', cannot_check: false, problem: null })])
})
afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  window.history.replaceState({}, '', '/')
})

describe('a tracker that cannot be checked', () => {
  it('has a badge and the reason in the list of pairs', async () => {
    const { container } = await wrap(<PairList pairs={[pair()]} indexers={[]} limit={10} onChanged={() => undefined} />)
    expect(container.querySelector('.pair-head .badge')!.textContent).toBe('Cannot be checked')
    expect(container.textContent).toContain(CANNOT_CHECK_TEXT)
    expect(container.textContent).toMatch(/On 4 days in a row none of the working torrents.*Is this the right site for the tracker\? Not working since/)
    expect(container.textContent!.match(/Is this the right site/g)).toHaveLength(1)
  })
  it('keeps an ordinary problem as it was', async () => {
    const { container } = await wrap(<PairList pairs={[pair({ cannot_check: false, failing_since: at(-20), problem: 'the indexer did not answer' })]} indexers={[]} limit={10} onChanged={() => undefined} />)
    expect(container.textContent).toContain('the indexer did not answer')
    expect(container.textContent).not.toContain('Cannot be checked')
  })
  it('has the badge on the Trackers tab', async () => {
    const h = (tracker_host: string) => ({ tracker_host, torrents: 12, working: 10, problems: 0, unregistered: 2, silent: 0, held: 0, healthy: true, hold: null, until: null, released: false }) as unknown as TrackerHealth
    const { container } = await wrap(<TrackerTable trackers={[h(H), h('b.example')]} blind={new Map([[H, pair()]])} />)
    const [a, b] = container.querySelectorAll('tbody tr')
    expect(a.textContent).toContain('Cannot be checked')
    expect(container.querySelector('.callout')!.textContent).toMatch(/^Cannot be checked: a\.example\..*no second opinion/)
    expect(container.querySelectorAll('.callout')).toHaveLength(1)
    expect(b.textContent).not.toContain('Cannot be checked')
  })
})

describe('the evidence of its torrents', () => {
  const info = async (l: object) => (await wrap(<ListingInfo c={cand(l)} blind={pair()} />)).container.textContent!
  it('says why there is no second opinion', async () => {
    const t = await info(listing(check('no_answer', 'control_failed')))
    expect(t).toContain(CANNOT_CHECK_TEXT)
    expect(t).not.toContain('The site could not tell')
  })
  it('keeps an older "not found" beside it', async () => {
    expect(await info(listing(check('no_answer', 'control_failed'), check('absent', null, 30)))).toMatch(/Not found on the site\..*no longer test the search/)
  })
  it('never hides "still listed": found is proof on its own', async () => {
    const t = await info(listing(check('listed', null)))
    expect(t).toContain("Still listed on the tracker's site.")
    expect(t).not.toContain('Cannot be checked')
  })
  it('is on the row, and asks about trackers only when a test failed', async () => {
    window.history.replaceState({}, '', '/candidates?kind=unregistered')
    vi.spyOn(api.settings, 'get').mockResolvedValue({ clean_unregistered: true } as Settings)
    vi.spyOn(api.clients, 'list').mockResolvedValue([])
    vi.spyOn(api.rules, 'list').mockResolvedValue([])
    vi.spyOn(api.unregistered, 'trackers').mockResolvedValue([])
    const list = vi.spyOn(api.candidates, 'list').mockResolvedValue({ items: [cand(listing(check('no_answer', 'empty')))], total: 1, page: 1, page_size: 100 })
    const a = await wrap(<CandidatesPage />)
    await settle()
    expect(a.container.querySelector('tbody')!.textContent).toContain('The site could not tell.')
    expect(pairs).not.toHaveBeenCalled()
    list.mockResolvedValue({ items: [cand(listing(check('no_answer', 'control_failed')))], total: 1, page: 1, page_size: 100 })
    const b = await wrap(<CandidatesPage />)
    await settle()
    expect(b.container.querySelector('tbody')!.textContent).toContain('Cannot be checked on its site.')
  })
  it('is on the card under "Not yet"', async () => {
    window.history.replaceState({}, '', '/automatic?list=missing')
    vi.spyOn(api.settings, 'get').mockResolvedValue({ unregistered_auto: 'show_only' } as Settings)
    vi.spyOn(api.candidates, 'list').mockResolvedValue({ items: [cand(listing(check('no_answer', 'control_failed')))], total: 1, page: 1, page_size: 25 })
    const { container } = await wrap(<AutomaticPage />)
    await settle()
    expect(container.querySelector('.auto-card')!.textContent).toContain(`Cannot be checked. ${CANNOT_CHECK_TEXT}`)
  })
})

describe('which trackers the dashboard names', () => {
  it('only those with torrents that are not decided yet', async () => {
    const list = vi.spyOn(api.candidates, 'list').mockResolvedValue({ items: [], total: 2, page: 1, page_size: 1 })
    expect(await affectedTrackers()).toEqual([{ host: H, torrents: 2 }])
    expect(list).toHaveBeenCalledTimes(1)
    expect(list.mock.calls[0][0]).toMatchObject({ kind: 'unregistered', tracker_host: H, status: ['waiting', 'eligible', 'pending_approval'] })
    list.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 1 })
    expect(await affectedTrackers()).toEqual([])
  })
  it('asks nothing without Prowlarr, or while it is switched off', async () => {
    vi.spyOn(api.prowlarr, 'get').mockResolvedValue(null)
    expect(await uncheckable()).toEqual([])
    vi.spyOn(api.prowlarr, 'get').mockResolvedValue({ enabled: false } as Prowlarr)
    expect(await uncheckable()).toEqual([])
    expect(pairs).not.toHaveBeenCalled()
  })
  it('does not repeat the badge in the reason', () => {
    expect(whyNot({ problem: 'cannot be checked: on 3 days' })).toBe('On 3 days')
    expect(whyNot({ problem: null })).toBe('')
  })
})
