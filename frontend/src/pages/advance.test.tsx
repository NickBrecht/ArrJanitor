import { act } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Candidate, DailyCheck, Dashboard, Force, ForceItem, ForcePreview, Settings } from '../api/types'
import { FeedbackProvider } from '../components/feedback'
import { WaitInfo } from '../components/WaitInfo'
import { AppContext, type AppCtx, type FeedbackCtx } from '../lib/ctx'
import { RouterProvider } from '../lib/router'
import { click, render, type } from '../test/render'
import { runVerb, verbConfirm } from './candidateActions'
import { ForceSection } from './CandidateDetail'
import { CandidatesPage } from './Candidates'
import { DailyCheckPanel, DailyCheckStatus } from './DailyCheck'
import { ForceDialog } from './ForceDialog'

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  window.history.replaceState({}, '', '/')
})
const GB = 1024 ** 3
const at = (h: number) => new Date(Date.now() + h * 3_600_000).toISOString()
const info = (over = {}) => ({ can_approve_now: false, can_approve_in_advance: true, ready_at: at(40), message: 'Not ready yet. Approve it for later.', can_force: true, ...over })
const adv = (over = {}) => ({ approved_by: 'user:admin', approved_at: at(-1), action: 'remove_with_data' as const, delete_data: true, unaccounted_files: 0, rare: false, ready_at: at(40), ready_at_when_approved: at(40), expected_removal_at: at(48), waits_for: [], ...over })
const cand = (id: number, over: Partial<Candidate> = {}) =>
  ({
    id, name: `T${id}`, client_name: 'Deluge', kind: 'superseded', requires_approval: false, status: 'waiting', planned_action: 'remove_with_data', delete_data: true, size_bytes: GB, reclaimable_bytes: GB, superseded_at: at(-90), eligible_at: at(40), unaccounted_files: 0,
    unmet: [{ code: 'seed_time_not_met', unit: 'seconds', have: 1, need: 2, until: null, message: 'seeded 5.7 of 7 days' }], reasons: [], media: [], media_server_checks: [], shares_data_with: [], shares_data_with_other_clients: [], possible_linked_copies: [], data_group: [], unregistered: null, approval: info(), advance_approval: null, approval_revoked: null, ...over,
  }) as Candidate
const ready = (id: number, over: Partial<Candidate> = {}) => cand(id, { status: 'pending_approval', unmet: [], approval: info({ can_approve_now: true, can_approve_in_advance: false, message: '' }), ...over })
const wrap = (ui: React.ReactNode, app: Partial<AppCtx> = {}) => render(<RouterProvider><AppContext.Provider value={{ mode: 'manual', dashboard: null, refreshDashboard: () => undefined, ...app } as AppCtx}><FeedbackProvider>{ui}</FeedbackProvider></AppContext.Provider></RouterProvider>)
const button = (text: string, root: ParentNode = document) => [...root.querySelectorAll('button')].find((b) => b.textContent!.includes(text)) ?? null
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const bodyText = async (o: { body: React.ReactNode }) => (await render(o.body)).container.textContent!
const fb = (ok = true) => ({ confirm: vi.fn(async () => ok), toast: vi.fn() }) satisfies FeedbackCtx

describe('approving a waiting torrent', () => {
  it('says that nothing is removed now, and sends the flag', async () => {
    const o = verbConfirm('approve', [cand(1)])!
    expect([o.title, o.confirmLabel, o.danger]).toEqual(['Approve "T1" for later?', 'Approve for later', false])
    const text = await bodyText(o)
    expect(text).toMatch(/Nothing is removed now\. Ready about .*The daily check removes it once all its rules are met\. Until then you can cancel/)
    expect(text).toContain('permanently deleted from disk later. You are not asked again before that.')
    expect(o.acknowledge).toBe('I understand that 1 GiB of files will be deleted later, without another question.')
    const send = vi.spyOn(api.candidates, 'act').mockResolvedValue({ candidate: cand(1, { advance_approval: adv() }), apply_run_id: null })
    const f = fb()
    expect(await runVerb('approve', [cand(1)], f)).toBeNull()
    expect(send).toHaveBeenCalledWith(1, 'approve', { deleteData: undefined, inAdvance: true })
    expect(f.toast).toHaveBeenCalledWith(expect.stringMatching(/^T1: Approved, will be removed when ready, about /))
  })
  it('shows two groups for a mixed selection, and who is left out and why', async () => {
    const totals = { torrent_only: { count: 0, bytes: 0 }, with_data: { count: 2, bytes: 2 * GB }, in_advance: { count: 1, bytes: GB } }
    const bulk = vi.spyOn(api.candidates, 'bulk').mockResolvedValue({ updated: [1, 2], errors: [{ id: 3, code: 'conflict', message: 'The client reports no tracker.' }], preview: true, approve_totals: totals, apply_run_id: null })
    const f = fb(false)
    await runVerb('approve', [ready(1), cand(2), cand(3)], f)
    expect(bulk.mock.calls).toEqual([[[1, 2, 3], 'approve', { preview: true, inAdvance: true }]])
    const o = (f.confirm.mock.calls as unknown as [Parameters<FeedbackCtx['confirm']>[0]][])[0][0]
    const { container } = await render(o.body)
    const groups = [...container.querySelectorAll('.when-groups section')].map((x) => x.textContent)
    expect(groups[0]).toMatch(/^Removed now: 1.*T1/)
    expect(groups[1]).toMatch(/^Removed later: 1.*T2.*Ready about/)
    expect(container.textContent).toContain('T3: The client reports no tracker.')
    expect(o.acknowledge).toContain('now and later')
  })
  it('sends no flag when all are ready', async () => {
    const send = vi.spyOn(api.candidates, 'act').mockResolvedValue({ candidate: ready(1, { status: 'approved' }), apply_run_id: 4 })
    await runVerb('approve', [ready(1)], fb())
    expect(send).toHaveBeenCalledWith(1, 'approve', { deleteData: undefined, inAdvance: false })
  })
  it('is cancelled with one tap, several after a question', async () => {
    const send = vi.spyOn(api.candidates, 'act').mockResolvedValue({ candidate: cand(1), apply_run_id: null })
    const f = fb()
    await runVerb('cancel', [cand(1, { advance_approval: adv() })], f)
    expect(f.confirm).not.toHaveBeenCalled()
    expect(send).toHaveBeenCalledWith(1, 'cancel', expect.anything())
    expect(f.toast).toHaveBeenCalledWith('T1: approval cancelled, nothing is removed')
    expect(verbConfirm('cancel', [cand(1), cand(2)])!.title).toBe('Cancel the approval of 2 candidates?')
  })
})

describe('waiting info', () => {
  it('says what it waits for, when it is ready, and why it cannot be approved', async () => {
    const a = await render(<WaitInfo c={cand(1)} now={Date.now()} />)
    expect(a.container.textContent).toMatch(/^Seeded 5\.7 of 7 daysReady about /)
    const b = await render(<WaitInfo c={cand(1, { unmet: [], approval: info({ can_approve_in_advance: false, ready_at: null, message: 'Its tracker has problems.' }) })} now={Date.now()} />)
    expect(b.container.textContent).toBe('No date known yetIts tracker has problems.')
  })
  it('shows an approval in advance, waiting or ready', async () => {
    const a = await render(<WaitInfo c={cand(1, { advance_approval: adv() })} now={Date.now()} />)
    expect(a.container.textContent).toMatch(/^\s*Approved, will be removed when ready, about .*Seeded 5\.7 of 7 days$/)
    const b = await render(<WaitInfo c={cand(1, { status: 'approved', advance_approval: adv() })} now={Date.now()} />)
    expect(b.container.textContent).toMatch(/Approved, will be removed when ready/)
    const c = await render(<WaitInfo c={ready(1)} now={Date.now()} />)
    expect(c.container.textContent).toBe('')
  })
})

describe('candidates page', () => {
  const daily: DailyCheck = { enabled: true, time: '04:00', timezone: 'Europe/Berlin', next_at: at(16), approved_waiting: 1, approved_ready: 1, last_at: null, last_run_id: null, last_result: null, limit_per_run: 20, due_next: 1, runs_next: 1, last_removal_at: at(16), message: '' }
  async function open(path: string, items: Candidate[]) {
    window.history.replaceState({}, '', path)
    vi.spyOn(api.settings, 'get').mockResolvedValue({ clean_unregistered: false, cross_seeds_use_hardlinks: false, max_actions_per_run: 20 } as Settings)
    vi.spyOn(api.clients, 'list').mockResolvedValue([])
    vi.spyOn(api.rules, 'list').mockResolvedValue([])
    const list = vi.spyOn(api.candidates, 'list').mockResolvedValue({ items, total: items.length, page: 1, page_size: 100 })
    const dashboard = { candidate_counts: {}, unregistered_counts: {}, tracker_holds: [], client_list_holds: [], daily_check: daily } as unknown as Dashboard
    const r = await wrap(<CandidatesPage />, { dashboard })
    await vi.waitFor(() => expect(list).toHaveBeenCalled())
    await settle()
    return { ...r, list }
  }
  const tick = async (c: HTMLElement, ...n: number[]) => {
    for (const i of n) await click(c.querySelectorAll('tbody input[type=checkbox]')[i])
  }
  it('offers "Approve for later" in the row and explains it', async () => {
    const { container } = await open('/candidates', [cand(1)])
    expect(button('Approve for later', container.querySelector('tbody')!)).not.toBeNull()
    expect(container.querySelector('.later-hint')!.textContent).toMatch(/removes nothing now\. The daily check \(04:00\)/)
  })
  it('and in the selection bar, with now and later apart', async () => {
    const { container } = await open('/candidates', [cand(1), cand(2), ready(3)])
    await tick(container, 0, 1)
    expect(button('Approve for later (2)', container.querySelector('.bulkbar')!)).not.toBeNull()
    await tick(container, 2)
    expect(button('Approve (1 now, 2 later)', container.querySelector('.bulkbar')!)).not.toBeNull()
  })
  it('gives the reason when a ticked torrent cannot be approved', async () => {
    const { container } = await open('/candidates', [cand(1, { approval: info({ can_approve_in_advance: false, message: 'The client reports no tracker.' }) })])
    await tick(container, 0)
    expect(container.querySelector('.bulkbar')!.textContent).toContain('It cannot be approved: The client reports no tracker.')
  })
  it('offers cancel, single and for several', async () => {
    const { container } = await open('/candidates', [cand(1, { advance_approval: adv() }), cand(2, { advance_approval: adv() })])
    expect(button('Cancel approval', container.querySelector('tbody')!)).not.toBeNull()
    expect(button('Approve for later', container.querySelector('tbody')!)).toBeNull()
    await tick(container, 0, 1)
    expect(button('Cancel approval (2)', container.querySelector('.bulkbar')!)).not.toBeNull()
  })
  it('keeps "Remove now" inside the More menu, not next to Approve', async () => {
    const { container } = await open('/candidates', [cand(1)])
    expect(button('Remove now', container)).toBeNull()
    await tick(container, 0)
    const b = button('Remove now', container)!
    expect(b.closest('details.more-menu')).not.toBeNull()
    expect(b.className).toContain('danger-outline')
  })
  it('filters what is approved in advance', async () => {
    const { container, list } = await open('/candidates', [cand(1)])
    await click([...container.querySelectorAll('.chip')].find((x) => x.textContent === 'Approved for later2')!)
    expect(list.mock.calls.some(([q]) => q!.advance === true && q!.status === undefined && q!.kind === undefined)).toBe(true)
  })
  it('shows a withdrawn approval with its reason', async () => {
    const { container } = await open('/candidates', [cand(1, { approval_revoked: { at: at(-2), cause: 'kept', from_action: 'remove_with_data', to_action: null, in_advance: true, message: 'Your approval was withdrawn: it has the label keep now.' } })])
    expect(container.querySelector('tbody')!.textContent).toContain('Your approval was withdrawn: it has the label keep now.')
  })
})

describe('daily check', () => {
  const d: DailyCheck = { enabled: true, time: '04:00', timezone: 'Europe/Berlin', next_at: at(16), approved_waiting: 0, approved_ready: 2, last_at: at(-8), last_run_id: 3, last_result: '2 torrents removed.', limit_per_run: 1, due_next: 2, runs_next: 1, last_removal_at: at(40), message: '' }
  it('says how many are due and how many follow because of the limit', async () => {
    const { container } = await wrap(<DailyCheckStatus d={d} />)
    expect(container.textContent).toMatch(/1 torrent will be removed then, if everything is still fine\.1 more is ready and follows on the next days, the last about .*: one check removes at most 1\./)
    expect(container.textContent).toContain('Rules, Global safety')
    expect(container.textContent).toContain('2 torrents removed.')
  })
  it('has nothing to do when nothing is approved, and warns when it is off', async () => {
    const { container } = await wrap(<DailyCheckStatus d={{ ...d, approved_ready: 0 }} />)
    expect(container.textContent).toContain('Nothing is approved in advance, so it has nothing to do.')
    const off = await wrap(<DailyCheckStatus d={{ ...d, enabled: false }} />)
    expect(off.container.textContent).toContain('The daily check is off')
  })
  it('saves switch and time, shows the time zone, and asks before switching off with approvals', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue({} as never)
    const s = { daily_check_enabled: true, daily_check_time: '04:00', max_actions_per_run: 20 } as Settings
    const { container } = await wrap(<DailyCheckPanel s={s} onSaved={() => undefined} />, { dashboard: { daily_check: d } as Dashboard })
    expect(container.textContent).toContain('Time zone of the server: Europe/Berlin')
    await type(container.querySelector('input[type=time]'), '05:30')
    await click(button('Save', container))
    expect(update).toHaveBeenCalledWith({ daily_check_enabled: true, daily_check_time: '05:30' })
    update.mockClear()
    await click(container.querySelector('input[type=checkbox]'))
    await click(button('Save', container))
    expect(update).not.toHaveBeenCalled()
    expect(document.querySelector('dialog')!.textContent).toContain('2 approved in advance are not removed while it is off')
    await click(button('Switch off', document.querySelector('dialog')!))
    expect(update).toHaveBeenCalledWith({ daily_check_enabled: false, daily_check_time: '05:30' })
  })
})

describe('remove now', () => {
  const item = (id: number, over: Partial<ForceItem> = {}): ForceItem => ({ candidate_id: id, client_id: 1, client_name: 'Deluge', hash: 'h', name: `T${id}`, kind: 'superseded', tracker_host: 'a.example', rule_name: 'Default', requested: true, group: null, action: 'remove_with_data', delete_data: true, size_bytes: GB, bytes_freed: GB, data_message: 'Nothing else uses them.', overrides: [{ code: 'seed_time_not_met', unit: 'seconds', have: 5, need: 7, until: null, message: 'seeded 5 of 7 days' }], blockers: [], hit_and_run: true, unaccounted_files: 0, rare: false, not_included: [], ...over })
  const pv = (items: ForceItem[], over: Partial<ForcePreview> = {}): ForcePreview => ({ max_items: 50, token: 'token-one', expires_at: at(1), evaluated_at: at(-1), items, torrent_only: { count: 0, bytes: 0 }, with_data: { count: items.length, bytes: items.length * GB }, warnings: ['The tracker may count this against you.'], refused: null, ...over })
  const force = (over: Partial<Force>): Force => ({ id: 7, status: 'running', requested_by: 'user:admin', requested_at: at(0), run_id: 1, message: '', results: [], preview: null, ...over })
  const dlg = () => document.querySelector('dialog')!
  const open = async (n = 1, onDone = vi.fn()) => {
    await render(<ForceDialog targets={Array.from({ length: n }, (_, i) => ({ id: i + 1, name: `T${i + 1}` }))} onClose={() => undefined} onDone={onDone} />)
    await settle()
    return onDone
  }
  const confirm = async (label = 'Remove 1 now') => {
    await click(dlg().querySelector('.force-ack input'))
    await click(button(label, dlg()))
  }

  it('is a separate, dangerous section in the detail, or says that it cannot be done', async () => {
    const a = await render(<ForceSection c={cand(1)} mode="manual" onForce={() => undefined} />)
    expect(button('Remove now…', a.container)!.className).toContain('danger-outline')
    const b = await render(<ForceSection c={cand(1, { approval: info({ can_force: false }) })} mode="manual" onForce={() => undefined} />)
    expect(b.container.textContent).toContain('cannot be removed ahead of time')
    expect(button('Show why', b.container)).not.toBeNull()
    const c = await render(<ForceSection c={cand(1)} mode="report" onForce={() => undefined} />)
    expect(c.container.textContent).toContain('report-only mode never removes anything')
    expect((await render(<ForceSection c={ready(1)} mode="manual" onForce={() => undefined} />)).container.textContent).toBe('')
  })
  it('shows everything from the preview and needs the tick', async () => {
    vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1), item(2, { requested: false, unaccounted_files: 1 })]))
    const send = vi.spyOn(api.candidates, 'force')
    await open()
    const t = dlg().textContent!
    for (const x of ['seeded 5 of 7 days', 'a.example · rule Default', 'Hit and run: the seeding rule for a.example is not met, so the tracker may count this against you.', 'Files deleted, up to 1 GiB', 'Nothing else uses them.', 'Uses the same files as a torrent you selected', '1 video file never imported.', '2 (up to 2 GiB)', 'The tracker may count this against you.', 'This cannot be undone.']) expect(t).toContain(x)
    expect((button('Remove 2 now', dlg()) as HTMLButtonElement).disabled).toBe(true)
    await click(button('Remove 2 now', dlg()))
    expect(send).not.toHaveBeenCalled()
  })
  it('sends the token once and shows the result', async () => {
    vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1)]))
    const send = vi.spyOn(api.candidates, 'force').mockResolvedValue(force({}))
    vi.spyOn(api.candidates, 'forceStatus').mockResolvedValue(force({ status: 'done', message: '1 torrent removed.', results: [{ candidate_id: 1, name: 'T1', result: 'ok', error: null, bytes_freed: GB }] }))
    const done = await open()
    await confirm()
    expect(dlg().textContent).toContain('Everything is checked once more')
    await vi.waitFor(() => expect(dlg().textContent).toContain('1 torrent removed.'), { timeout: 4000 })
    expect(send.mock.calls).toEqual([['token-one']])
    expect(dlg().textContent).toContain('1 GiB freed')
    expect(done).toHaveBeenCalled()
  })
  it('a refusal shows what became worse, unticks, and is never sent again by itself', async () => {
    vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1)]))
    const send = vi.spyOn(api.candidates, 'force').mockResolvedValue(force({}))
    vi.spyOn(api.candidates, 'forceStatus').mockResolvedValue(force({ status: 'refused', message: 'Nothing was removed. The situation is worse.', preview: pv([item(1, { unaccounted_files: 2 })], { token: 'token-two' }) }))
    await open()
    await confirm()
    await vi.waitFor(() => expect(dlg().textContent).toContain('Nothing was removed.'), { timeout: 4000 })
    expect(dlg().textContent).toContain('T1: 2 video files in it were never imported (before: 0)')
    expect(dlg().textContent!.match(/Nothing was removed\./g)).toHaveLength(1)
    expect(send).toHaveBeenCalledTimes(1)
    expect((button('Remove 1 now', dlg()) as HTMLButtonElement).disabled).toBe(true)
    await confirm()
    expect(send.mock.calls[1]).toEqual(['token-two'])
  })
  it('handles a refusal at once (409), with and without a new preview', async () => {
    const preview = vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1)]))
    const send = vi.spyOn(api.candidates, 'force').mockRejectedValueOnce(new ApiError(409, 'conflict', 'It is worse now.', { preview: pv([item(1, { hit_and_run: true, bytes_freed: 2 * GB })], { token: 'token-two' }) }))
    await open()
    await confirm()
    expect(dlg().textContent).toContain('T1: more files would be deleted: 2 GiB instead of 1 GiB')
    send.mockRejectedValueOnce(new ApiError(409, 'conflict', 'This check was used already.'))
    await confirm()
    expect(dlg().textContent).toContain('This check was used already.')
    expect(button('Remove 1 now', dlg())).toBeNull()
    await click(button('Check again', dlg()))
    expect(preview).toHaveBeenCalledTimes(2)
    expect(button('Remove 1 now', dlg())).not.toBeNull()
  })
  it('takes the button away when the preview expires', async () => {
    vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1)], { expires_at: new Date(Date.now() + 60).toISOString() }))
    await open()
    expect(button('Remove 1 now', dlg())).not.toBeNull()
    await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
    expect(button('Remove 1 now', dlg())).toBeNull()
    expect(dlg().textContent).toContain('These numbers are too old.')
  })
  it('says why one cannot be forced and goes on without it', async () => {
    const preview = vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1, { blockers: [{ code: 'no_tracker_host', message: 'The client reports no tracker.' }] }), item(2)], { token: null, refused: 'T1 cannot be removed ahead of time.' }))
    await open(2)
    expect(dlg().textContent).toMatch(/This cannot be done\. T1 cannot be removed.*Cannot be removed now\.The client reports no tracker\./)
    expect(dlg().querySelector('.force-items > li')!.textContent).not.toMatch(/Skipped|Hit and run/)
    expect(button('Remove 2 now', dlg())).toBeNull()
    await click(button('Go on without it', dlg()))
    expect(preview.mock.calls[1][0]).toEqual([{ id: 2, whole_group: false }])
  })
  it('lets the owner choose the whole group, or keep the files', async () => {
    const m = { candidate_id: 9, client_id: 1, client_name: 'Deluge', hash: 'x', name: 'Twin', status: 'waiting' as const }
    const preview = vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1, { not_included: [m] })]))
    await open()
    expect(dlg().textContent).toContain('1 other torrent uses the same files and stays, so the files stay, too: Twin (Deluge)')
    await click(button('Remove all 2 together', dlg()))
    expect(preview.mock.calls[1][0]).toEqual([{ id: 1, whole_group: true }])
    await click(button('Keep all files instead', dlg()))
    expect(preview.mock.calls[2][0]).toEqual([{ id: 1, whole_group: true, delete_data: false }])
  })
  it('takes the maximum from the server, group members included', async () => {
    vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1), item(2), item(3, { requested: false })], { max_items: 2, token: null, refused: 'This is 3 torrents.' }))
    await open(2)
    expect(dlg().textContent).toContain('At most 2 at once. These are 3, with the torrents that share files.')
    expect(button('Remove', dlg())).toBeNull()
  })
  it('names every torrent once', async () => {
    const preview = vi.spyOn(api.candidates, 'forcePreview').mockResolvedValue(pv([item(1)]))
    await render(<ForceDialog targets={[{ id: 1, name: 'T1' }, { id: 1, name: 'T1' }]} onClose={() => undefined} onDone={() => undefined} />)
    expect(preview.mock.calls).toEqual([[[{ id: 1, whole_group: false }]]])
  })
})
