import { act } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/endpoints'
import type { Candidate, Dashboard, TrackerHealth, TrackerHold } from '../api/types'
import { FeedbackProvider } from '../components/feedback'
import { HoldNote } from '../components/ReleaseHold'
import { readyText } from '../lib/advance'
import { AppContext, type AppCtx } from '../lib/ctx'
import { formatDate } from '../lib/format'
import { RouterProvider } from '../lib/router'
import { holdExpiresHelp, holdOf } from '../lib/unregistered'
import { click, render, type } from '../test/render'
import { AutoCard } from './Automatic'
import { DashboardPage } from './Dashboard'
import { TrackerHolds, UnregisteredForm } from './Unregistered'

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})
const until = new Date(Date.now() + 9 * 86_400_000).toISOString()
const hold = (over: Partial<TrackerHold> = {}): TrackerHold => ({ tracker_host: 'a.example', kind: 'share', held: 3, unregistered: 3, total: 5, since: new Date().toISOString(), until: null, can_release: true, released: false, ...over })
const refreshDashboard = vi.fn()
const wrap = (ui: React.ReactNode, holds: TrackerHold[] = []) => render(<RouterProvider><AppContext.Provider value={{ mode: 'manual', dashboard: { tracker_holds: holds } as unknown as Dashboard, refreshDashboard } as unknown as AppCtx}><FeedbackProvider>{ui}</FeedbackProvider></AppContext.Provider></RouterProvider>)
const button = (text: string, root: ParentNode = document) => [...root.querySelectorAll('button')].find((b) => b.textContent!.trim().includes(text)) ?? null
const OFF = 'until the tracker is fine again or you release it'
const reasons = [{ code: 'unregistered_tracker_hold' as const, message: 'held' }]
const form = { clean_unregistered: true, unregistered_min_scans: 3, unregistered_min_hours: 48, unregistered_auto: 'off' as const, outage_hold_expires: false, outage_hold_days: 14 }

describe('the setting', () => {
  it('is off, greys out the days, explains itself and says when to use it', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue({} as never)
    const { container } = await wrap(<UnregisteredForm s={form} onSaved={() => undefined} />)
    const field = (t: string) => { const l = [...container.querySelectorAll('label')].find((x) => x.textContent!.startsWith(t))!; return (l.htmlFor ? document.getElementById(l.htmlFor) : l.querySelector('input')) as HTMLInputElement }
    expect(field('After this many days').disabled).toBe(true)
    expect(container.textContent).toMatch(/held until the tracker is fine again or you release them\. First run\? Switch this on with 2 days/)
    await click(field('Let go of torrents after a suspected outage'))
    expect(field('After this many days').disabled).toBe(false)
    expect(container.textContent).toContain('are held for 14 days at most')
    expect(container.textContent).not.toContain('First run?')
    await type(field('After this many days'), '1')
    await click(button('Save', container))
    expect(update).not.toHaveBeenCalled()
    await type(field('After this many days'), '10')
    expect(container.textContent).toContain('are held for 10 days at most')
    await click(button('Save', container))
    expect(update).toHaveBeenCalledWith(expect.objectContaining({ outage_hold_expires: true, outage_hold_days: 10 }))
  })
  it('has one sentence for each state', () => {
    expect(holdExpiresHelp(true, 2)).toContain('for 2 days at most, counted from the first report')
    expect(holdExpiresHelp(false, 14)).not.toMatch(/\d/)
  })
})

describe('every place that says how long', () => {
  it('a torrent: with the date, or until it is fine again, and the button', async () => {
    const a = await wrap(<HoldNote hold={hold()} />)
    expect(a.container.textContent).toContain(`this torrent is held ${OFF}.`)
    expect(button('Release hold', a.container)).toBeTruthy()
    const b = await wrap(<HoldNote hold={hold({ until })} />)
    expect(b.container.textContent).toContain(`held until ${formatDate(until)}, or until you release it.`)
    expect((await wrap(<HoldNote hold={hold({ released: true, can_release: false })} />)).container.textContent).toContain('Released, checked again at the next scan.')
  })
  it('releases after a question, for the whole tracker', async () => {
    const release = vi.spyOn(api.unregistered, 'releaseHold').mockResolvedValue({ released: 3 })
    const { container } = await wrap(<HoldNote hold={hold()} />)
    await click(button('Release hold', container))
    expect(release).not.toHaveBeenCalled()
    await click(button('Release hold', document.querySelector('dialog')!))
    expect(release).toHaveBeenCalledWith('a.example')
    expect(refreshDashboard).toHaveBeenCalled()
  })
  it('the card under "Not yet"', async () => {
    const c = { id: 1, name: 'T', tracker_host: 'a.example', client_name: 'Deluge', size_bytes: 1, status: 'waiting', reasons, listing: null, unregistered: null, auto_removal: { ready: false, reasons, message: '', since: null } } as unknown as Candidate
    const { container } = await wrap(<ul><AutoCard c={c} onOpen={() => undefined} /></ul>, [hold()])
    expect(container.textContent).toContain(`Held ${OFF}.`)
    expect(button('Release hold', container)).toBeTruthy()
    expect(button('Release hold', (await wrap(<ul><AutoCard c={c} onOpen={() => undefined} /></ul>, [hold({ kind: 'unhealthy', can_release: false })])).container)).toBeNull()
  })
  it('the notes on the Trackers tab', async () => {
    const t = { tracker_host: 'a.example', torrents: 5, working: 2, problems: 0, unregistered: 3, silent: 0, healthy: true, hold: 'share', held: 3, since: null, until: null, can_release: true, released: false } as TrackerHealth
    expect((await wrap(<TrackerHolds trackers={[t]} onChanged={() => undefined} />)).container.textContent).toContain(`3 torrents wait ${OFF}.`)
    expect((await wrap(<TrackerHolds trackers={[{ ...t, until }]} onChanged={() => undefined} />)).container.textContent).toContain(`3 torrents wait until ${formatDate(until)}, or until you release it.`)
  })
  it('the dashboard, with a button for each that can be released', async () => {
    const d = { sources: { instances_total: 1, instances_enabled: 1, instances_failing: 0, clients_total: 1, clients_enabled: 1, clients_failing: 0, media_servers_total: 0, media_servers_enabled: 0, media_servers_failing: 0 }, candidate_counts: {}, unregistered_counts: {}, client_list_holds: [], file_indexing: [], recent_actions: [], last_run: null, mode: 'manual', tracker_holds: [hold(), hold({ tracker_host: 'b.example', kind: 'unhealthy', held: 1, can_release: false }), hold({ tracker_host: 'c.example', until }), hold({ tracker_host: 'd.example' })] } as unknown as Dashboard
    vi.spyOn(api, 'dashboard').mockResolvedValue(d)
    vi.spyOn(api.settings, 'get').mockResolvedValue({} as never)
    vi.spyOn(api.audit, 'list').mockResolvedValue({ items: [], total: 0, page: 1, page_size: 10 })
    const { container } = await wrap(<DashboardPage />)
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
    const li = [...container.querySelectorAll('.hold-list li')].map((x) => x.textContent)
    expect(li).toEqual([`a.example: 3 torrents, ${OFF}. Release hold`, 'b.example: 1 torrent, until the tracker works again.', `c.example: 3 torrents, until ${formatDate(until)}, or until you release it. Release hold`])
    expect(container.textContent).toContain('1 more')
  })
  it('the date of a waiting torrent', () => {
    expect(readyText({ approval: null, eligible_at: null, unmet: [], reasons }, Date.now())).toBe(`No date: ${OFF}`)
    expect(readyText({ approval: null, eligible_at: null, unmet: [{ code: 'unregistered_tracker_hold', unit: null, have: null, need: null, until, message: '' }], reasons }, Date.now())).toMatch(/^Held until .*, or until you release it$/)
  })
  it('only for a torrent that is held', () => {
    expect(holdOf({ reasons: [], tracker_host: 'a.example' }, { tracker_holds: [hold()] })).toBeUndefined()
    expect(holdOf({ reasons, tracker_host: 'a.example' }, { tracker_holds: [hold()] })).toBeTruthy()
  })
})
