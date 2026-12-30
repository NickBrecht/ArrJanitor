import { act } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/endpoints'
import type { DailyCheck, Dashboard, Run, Settings } from '../api/types'
import { FeedbackProvider } from '../components/feedback'
import { readyText } from '../lib/advance'
import { AppContext, type AppCtx } from '../lib/ctx'
import { humanizeMessage, runSummary } from '../lib/labels'
import { RouterProvider } from '../lib/router'
import { intervalText, RUN_KIND } from '../lib/schedules'
import { click, render, type } from '../test/render'
import { FullScanPanel, RecheckPanel, SchedulesOverview } from './Schedules'

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})
const at = (h: number) => new Date(Date.now() + h * 3_600_000).toISOString()
const daily: DailyCheck = { enabled: true, time: '04:00', timezone: 'Europe/Berlin', next_at: at(16), approved_waiting: 0, approved_ready: 2, last_at: at(-8), last_run_id: 3, last_result: '2 torrents removed.', limit_per_run: 20, due_next: 2, runs_next: 2, last_removal_at: null, message: '' }
const run = (trigger: Run['trigger'], over: object = {}): Run => ({ id: 1, trigger, mode: 'manual', dry_run: false, status: 'succeeded', started_at: at(-2), finished_at: at(-2), error: null, failures: [], stats: { evaluated: true, torrents_seen: 58, arr_grabbed: 40, superseded: 5, eligible: 3, waiting: 2 }, ...over }) as unknown as Run
const s = (over: Partial<Settings> = {}) => ({ scheduler_enabled: true, full_scan_daily: true, scan_interval_minutes: 60, daily_check_enabled: true, daily_check_time: '04:00', recheck_enabled: true, recheck_interval_minutes: 180, ...over }) as Settings
const dash = (over: Partial<Dashboard> = {}) => ({ last_run: run('manual', { id: 9 }), next_run_at: at(16), next_recheck_at: at(1), last_recheck: run('recheck', { id: 5 }), last_full_scan: run('daily_check', { id: 4 }), daily_check: daily, ...over }) as Dashboard
const wrap = (ui: React.ReactNode, dashboard: Dashboard | null = dash()) => render(<RouterProvider><AppContext.Provider value={{ mode: 'manual', dashboard, refreshDashboard: () => undefined } as AppCtx}><FeedbackProvider>{ui}</FeedbackProvider></AppContext.Provider></RouterProvider>)
const button = (text: string, root: ParentNode = document) => [...root.querySelectorAll('button')].find((b) => b.textContent!.trim().includes(text)) ?? null
const field = (c: ParentNode, text: string) => { const l = [...c.querySelectorAll('label')].find((x) => x.textContent!.startsWith(text))!; return (l.htmlFor ? document.getElementById(l.htmlFor) : l.querySelector('input'))! }
const pick = async (el: Element, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(el, value)
  el.dispatchEvent(new Event('change', { bubbles: true }))
})

describe('the dashboard', () => {
  it('shows both schedules with next and last, and which one can remove', async () => {
    const t = (await wrap(<SchedulesOverview d={dash()} s={s()} />)).container.textContent!
    expect(t).toMatch(/Check torrents on the listEvery 3 hours\. Removes nothing\.Next: .*Last: .*58 torrents looked at · 3 ready · 2 waiting/)
    expect(t).toMatch(/Full scanOnce a day at 04:00\. Of the two, only this one can remove anything\.Next: .*5 superseded/)
    expect(t).toContain('2 torrents will be removed then')
    expect(t).not.toContain('Daily check')
  })
  it('keeps the daily check apart while full scans run at an interval, as after the upgrade', async () => {
    const t = (await wrap(<SchedulesOverview d={dash({ next_recheck_at: null, last_recheck: null })} s={s({ full_scan_daily: false, recheck_enabled: false })} />)).container.textContent!
    expect(t).toMatch(/list ?Removes nothing\.Switched off\.None has run yet\.Full scanEvery hour\./)
    expect(t).toMatch(/Daily checkNext: /)
  })
})

describe('the offer after an upgrade', () => {
  const off = s({ full_scan_daily: false, recheck_enabled: false })
  it('appears while both are off, and stays away after "Not now"', async () => {
    localStorage.clear()
    expect((await wrap(<SchedulesOverview d={dash()} s={s({ recheck_enabled: false })} />)).container.textContent).not.toContain('New: two schedules')
    const { container } = await wrap(<SchedulesOverview d={dash()} s={off} />)
    expect(container.textContent).toContain('Both are off until you turn them on')
    await click(button('Not now', container))
    expect(container.textContent).not.toContain('New: two schedules')
    expect((await wrap(<SchedulesOverview d={dash()} s={off} />)).container.textContent).not.toContain('New: two schedules')
    localStorage.clear()
  })
})

describe('settings', () => {
  it('the check of the list: hours, limits, on and off', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue({} as never)
    const { container } = await wrap(<RecheckPanel s={s()} onSaved={() => undefined} />)
    expect(container.textContent).toMatch(/asks only your download clients.*It never removes anything\./)
    await type(field(container, 'Every (hours)'), '0.2')
    await click(button('Save', container))
    expect(container.textContent).toContain('From 0.5 to 24 hours.')
    await type(field(container, 'Every (hours)'), '1.5')
    await click(button('Save', container))
    expect(update).toHaveBeenLastCalledWith({ recheck_enabled: true, recheck_interval_minutes: 90 })
  })
  it('the full scan: once a day or at an interval, with the time and its zone', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue({} as never)
    const { container } = await wrap(<FullScanPanel s={s({ full_scan_daily: false })} onSaved={() => undefined} />)
    expect(container.textContent).toMatch(/Of the two, only the full scan can remove anything/)
    expect(container.textContent).toContain('Scan every (minutes)')
    await pick(field(container, 'How often'), 'daily')
    expect(container.textContent).not.toContain('Scan every (minutes)')
    expect(container.textContent).toMatch(/the later a replaced torrent is found.*Part of the full scan.*Time of the full scan.*Europe\/Berlin/)
    await type(container.querySelector('input[type=time]'), '05:30')
    await click(button('Save', container))
    expect(update).toHaveBeenCalledWith({ scheduler_enabled: true, full_scan_daily: true, daily_check_enabled: true, daily_check_time: '05:30', scan_interval_minutes: 60 })
  })
  it('asks before it stops removing what was approved in advance', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue({} as never)
    const { container } = await wrap(<FullScanPanel s={s()} onSaved={() => undefined} />)
    await click(field(container, 'Daily check'))
    await click(button('Save', container))
    expect(update).not.toHaveBeenCalled()
    expect(document.querySelector('dialog')!.textContent).toContain('2 approved in advance are not removed while it is off')
    await click(button('Switch off', document.querySelector('dialog')!))
    expect(update).toHaveBeenCalledWith(expect.objectContaining({ daily_check_enabled: false }))
  })
})

describe('wording', () => {
  it('names the kind of every run', () => {
    expect(RUN_KIND).toMatchObject({ recheck: 'Check of the list', scheduled: 'Full scan', manual: 'Full scan', daily_check: 'Full scan', apply: 'Removal' })
    expect(humanizeMessage('Recheck run started (manual)')).toBe('Check of the list: run started (manual)')
  })
  it('says nothing about Sonarr and Radarr for a check of the list', () => {
    expect(runSummary(run('recheck'))).toBe('58 torrents looked at · 3 ready · 2 waiting')
    expect(runSummary(run('recheck', { stats: { evaluated: false, torrents_seen: 58 } }))).toMatch(/decided again after the next full scan/)
    expect(runSummary(run('recheck', { stats: { evaluated: false, torrents_seen: 58 }, failures: [{ name: 'Deluge' }] }))).toMatch(/Deluge could not be read/)
  })
  it('intervals, and a torrent that waits for the full scan', () => {
    expect([30, 60, 90, 180, 1440, 2880, 45].map(intervalText)).toEqual(['30 minutes', 'hour', '1.5 hours', '3 hours', '24 hours', '2 days', '45 minutes'])
    expect(readyText({ approval: null, eligible_at: at(-1), unmet: [], reasons: [{ code: 'awaits_full_scan', message: '' }] }, Date.now())).toBe('Ready at the next full scan')
  })
})
