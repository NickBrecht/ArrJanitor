import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/endpoints'
import type { Candidate, Dashboard, Mode, Settings } from '../api/types'
import { FeedbackProvider } from '../components/feedback'
import { AppContext, type AppCtx } from '../lib/ctx'
import { RouterProvider } from '../lib/router'
import { click, render } from '../test/render'
import { CandidatesPage } from './Candidates'

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  window.history.replaceState({}, '', '/')
})
const since = new Date(Date.now() - 20 * 3_600_000).toISOString()
const row = (id: number, over: Partial<Candidate> = {}) =>
  ({
    id, name: `T${id}`, client_name: 'Deluge', kind: 'unregistered', requires_approval: true, status: 'pending_approval', planned_action: 'remove_keep_data', delete_data: false, size_bytes: 1024, reclaimable_bytes: 0,
    superseded_at: since, eligible_at: null, unmet: [], unaccounted_files: 0, media: [], reasons: [], media_server_checks: [], shares_data_with: [], shares_data_with_other_clients: [], possible_linked_copies: [], data_group: [],
    unregistered: { tracker_host: 'tracker.example.org', message: 'Unregistered torrent', since, scans: 2, required_scans: 3, confirmed_from: new Date(Date.now() + 28 * 3_600_000 + 60_000).toISOString(), data_choice: 'keep', delete_data_chosen: null }, ...over,
  }) as Candidate

async function open(path: string, on: boolean, items: Candidate[] = [], mode: Mode = 'manual') {
  window.history.replaceState({}, '', path)
  vi.spyOn(api.settings, 'get').mockResolvedValue({ clean_unregistered: on, cross_seeds_use_hardlinks: false } as Settings)
  vi.spyOn(api.clients, 'list').mockResolvedValue([])
  vi.spyOn(api.rules, 'list').mockResolvedValue([])
  const list = vi.spyOn(api.candidates, 'list').mockResolvedValue({ items, total: items.length, page: 1, page_size: 100 })
  vi.spyOn(api.unregistered, 'trackers').mockResolvedValue([])
  const dashboard = { candidate_counts: { waiting: 14 }, unregistered_counts: { waiting: 5 }, tracker_holds: [], client_list_holds: [], unregistered_pending: 2, kept_by_media_server: 0 } as unknown as Dashboard
  const app = { mode, dashboard, refreshDashboard: () => undefined } as unknown as AppCtx
  const r = await render(<RouterProvider><AppContext.Provider value={app}><FeedbackProvider><CandidatesPage /></FeedbackProvider></AppContext.Provider></RouterProvider>)
  await vi.waitFor(() => expect(list).toHaveBeenCalled())
  await click(document.body) // flush the loaded state
  return { ...r, list }
}
const tabs = (c: HTMLElement) => [...c.querySelectorAll('[role=tab]')]

describe('superseded and unregistered are separate lists', () => {
  it('has no tabs and no kind filter while the setting is off', async () => {
    const { container, list } = await open('/candidates', false)
    expect(tabs(container)).toHaveLength(0)
    expect(list.mock.calls.every(([q]) => q!.kind === undefined)).toBe(true)
    expect(container.textContent).toContain('Waiting14')
  })
  it('asks for one kind per tab', async () => {
    const { container, list } = await open('/candidates', true)
    expect(tabs(container).map((t) => t.textContent)).toEqual(['Superseded', 'Unregistered2', 'Trackers'])
    expect(container.textContent).toContain('Waiting9')
    expect(list.mock.calls.at(-1)![0]!.kind).toBe('superseded')
    await click(tabs(container)[1])
    expect(list.mock.calls.at(-1)![0]!.kind).toBe('unregistered')
    expect(container.textContent).toContain('Making sure5')
    expect(container.textContent).toContain('Seed time, ratio and grace rules do not apply here')
  })
  it('shows tracker message, what is still needed and what happens to the files', async () => {
    const { container } = await open('/candidates?kind=unregistered', true, [row(1, { status: 'waiting' })])
    const text = container.querySelector('tbody')!.textContent
    expect(text).toContain('tracker.example.org: “Unregistered torrent”')
    expect(text).toContain('1 more scan and 1 d 4 h still needed')
    expect(text).toContain('Files kept')
  })
  it('has no "select all", so only ticked torrents can be approved, in automatic mode too', async () => {
    const { container } = await open('/candidates?kind=unregistered', true, [row(1), row(2)], 'auto')
    expect(container.querySelector('thead input')).toBeNull()
    expect(container.querySelector('.bulkbar')).toBeNull()
    for (const b of container.querySelectorAll('tbody input[type=checkbox]')) await click(b)
    expect(container.querySelector('.bulkbar')!.textContent).toContain('Approve (2)')
  })
  it('offers approval in automatic mode for a superseded torrent with videos that were never imported', async () => {
    const { container } = await open('/candidates', true, [row(1, { kind: 'superseded', unaccounted_files: 2 }), row(2, { kind: 'superseded', requires_approval: false })], 'auto')
    const rows = container.querySelectorAll('tbody tr')
    expect(rows[0].textContent).toContain('2 video files never imported')
    expect(rows[0].textContent).toContain('Approve')
    expect(rows[1].textContent).not.toContain('Approve')
  })
})
