import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Candidate, CandidateBulkOut, ClientListHold, TrackerHealth, TrackerMessage } from '../api/types'
import { FeedbackProvider } from '../components/feedback'
import { ListHoldBanner } from '../components/ListHolds'
import type { FeedbackCtx } from '../lib/ctx'
import { RouterProvider } from '../lib/router'
import { click, render, type } from '../test/render'
import { runVerb, verbConfirm, filesChoiceConfirm } from './candidateActions'
import { StateNotes, SummaryAndNotes } from './CandidateDetail'
import { MessageLists } from './TrackerMessages'
import { NeverImported, TrackerHolds, TrackerTable, UnregisteredDetail, UnregisteredForm } from './Unregistered'

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})
const GB = 1024 ** 3
const H = 3_600_000
const now = Date.now()
const at = (h: number) => new Date(now + h * H).toISOString()
const wrap = (ui: React.ReactNode) => render(<RouterProvider><FeedbackProvider>{ui}</FeedbackProvider></RouterProvider>)
const button = (text: string, root: ParentNode = document) => [...root.querySelectorAll('button')].find((b) => b.textContent!.includes(text)) ?? null

function cand(id: number, over: Partial<Candidate> = {}): Candidate {
  return {
    id, name: `T${id}`, client_name: 'Deluge', kind: 'unregistered', requires_approval: true, status: 'pending_approval', planned_action: 'remove_keep_data', delete_data: false,
    size_bytes: GB, reclaimable_bytes: 0, reasons: [], unmet: [], unaccounted_files: 0, unregistered: { tracker_host: 'tracker.example.org', message: 'Unregistered torrent', since: at(-20), scans: 2, required_scans: 3, confirmed_from: at(28), data_choice: 'keep', delete_data_chosen: null }, ...over,
  } as Candidate
}
const feedback = (answer: boolean) => ({ confirm: vi.fn(async () => answer), toast: vi.fn() }) satisfies FeedbackCtx
const bulkOut = (over: Partial<CandidateBulkOut>): CandidateBulkOut => ({ updated: [], errors: [], apply_run_id: null, preview: false, approve_totals: null, ...over })

describe('approving several', () => {
  const totals = { torrent_only: { count: 1, bytes: 5 * GB }, with_data: { count: 1, bytes: 3 * GB }, in_advance: { count: 0, bytes: 0 } }
  it('asks the server first, shows its numbers, and sends only the ids it accepted', async () => {
    const bulk = vi.spyOn(api.candidates, 'bulk').mockImplementation(async (ids, _v, o) => (o?.preview ? bulkOut({ updated: [1, 2], errors: [{ id: 3, code: 'conflict', message: 'waiting' }], preview: true, approve_totals: totals }) : bulkOut({ updated: ids, apply_run_id: 7 })))
    const fb = feedback(true)
    expect(await runVerb('approve', [cand(1), cand(2), cand(3)], fb)).toBe(7)
    expect(bulk.mock.calls).toEqual([[[1, 2, 3], 'approve', { preview: true, inAdvance: false }], [[1, 2], 'approve', { inAdvance: false }]])
    const o = (fb.confirm.mock.calls as unknown as [Parameters<FeedbackCtx['confirm']>[0]][])[0][0]
    const { container } = await render(o.body)
    const rows = [...container.querySelectorAll('.approve-totals > div')].map((d) => d.textContent)
    expect(rows).toEqual(['Remove the torrent only, files stay1 (5 GiB)', 'Remove the torrent and delete its files1 (up to 3 GiB)'])
    expect(container.textContent).toContain('Left out: 1T3: waiting')
    expect(o.acknowledge).toContain('3 GiB')
  })
  it('changes nothing when the owner cancels or nothing can be approved', async () => {
    const bulk = vi.spyOn(api.candidates, 'bulk').mockResolvedValue(bulkOut({ updated: [1, 2], preview: true, approve_totals: totals }))
    expect(await runVerb('approve', [cand(1), cand(2)], feedback(false))).toBeUndefined()
    expect(bulk).toHaveBeenCalledTimes(1)
    bulk.mockResolvedValue(bulkOut({ errors: [{ id: 1, code: 'conflict', message: 'not ready' }], preview: true }))
    const fb = feedback(true)
    expect(await runVerb('approve', [cand(1), cand(2)], fb)).toBeUndefined()
    expect(fb.confirm).not.toHaveBeenCalled()
    expect(fb.toast).toHaveBeenCalledWith(expect.stringContaining('not ready'), 'warn')
  })
  it('needs no tick when no files are deleted', () => {
    const o = verbConfirm('approve', [cand(1), cand(2)])!
    expect([o.danger, o.acknowledge]).toEqual([false, undefined])
  })
})

describe('the choice about the files of one torrent', () => {
  it('deletes only after its own confirmation, for that one id', async () => {
    const act = vi.spyOn(api.candidates, 'act').mockResolvedValue({ candidate: cand(1, { status: 'approved' }), apply_run_id: 3 })
    const fb = feedback(true)
    await runVerb('approve', [cand(1)], fb, true)
    expect(act).toHaveBeenCalledWith(1, 'approve', { deleteData: true, inAdvance: false })
    expect(fb.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: 'Delete the files too?', danger: true, acknowledge: expect.stringContaining('1 GiB') }))
    act.mockClear()
    await runVerb('approve', [cand(1)], feedback(false), true)
    expect(act).not.toHaveBeenCalled()
  })
  it('sends no choice with a plain approval', async () => {
    const act = vi.spyOn(api.candidates, 'act').mockResolvedValue({ candidate: cand(1, { status: 'approved' }), apply_run_id: 3 })
    await runVerb('approve', [cand(1)], feedback(true))
    expect(act).toHaveBeenCalledWith(1, 'approve', { deleteData: undefined, inAdvance: false })
  })
  it('repeats why the files would be kept', async () => {
    const { container } = await render(filesChoiceConfirm(cand(1, { reasons: [{ code: 'unregistered_data_kept', message: 'Never imported.' }] }), true).body)
    expect(container.textContent).toContain('ArrJanitor would keep these files: Never imported.')
  })
})

describe('client list hold', () => {
  const hold: ClientListHold = { reason: 'list_dropped', known: 3400, listed: 412, missing: 2988, since: at(-1), last_seen_at: at(0), accepted: false, can_accept: true }
  const h = (over: Partial<ClientListHold> = {}) => ({ client_id: 1, client_name: 'Deluge', hold: { ...hold, ...over } })
  it('shows the counts and what is paused; accepting sends the listed count after a tick', async () => {
    const accept = vi.spyOn(api.clients, 'acceptList').mockResolvedValue({} as never)
    const changed = vi.fn()
    const { container } = await wrap(<ListHoldBanner h={h()} onChanged={changed} />)
    expect(container.textContent).toMatch(/Known3,400Listed412Missing2,988/)
    expect(container.textContent).toContain('removes nothing from any client')
    await click(button('This is correct, accept 412 torrents'))
    const dlg = document.querySelector('dialog')!
    expect(dlg.textContent).toContain('2,988 torrents are really gone')
    expect((button('This is correct', dlg) as HTMLButtonElement).disabled).toBe(true)
    await click(dlg.querySelector('input[type=checkbox]'))
    await click(button('This is correct', dlg))
    expect(accept).toHaveBeenCalledWith(1, 412)
    expect(changed).toHaveBeenCalled()
  })
  it('says when the numbers changed', async () => {
    vi.spyOn(api.clients, 'acceptList').mockRejectedValue(new ApiError(409, 'conflict', 'count changed'))
    await wrap(<ListHoldBanner h={h()} onChanged={() => undefined} />)
    await click(button('This is correct'))
    await click(document.querySelector('dialog input[type=checkbox]'))
    await click(button('This is correct', document.querySelector('dialog')!))
    expect(document.querySelector('.toasts')!.textContent).toContain('The numbers for Deluge changed')
  })
  it('has no button when it cannot be accepted or already was', async () => {
    const a = await wrap(<ListHoldBanner h={h({ reason: 'list_unstable', can_accept: false })} onChanged={() => undefined} />)
    expect(button('This is correct', a.container)).toBeNull()
    const b = await wrap(<ListHoldBanner h={h({ accepted: true, can_accept: false })} onChanged={() => undefined} />)
    expect(b.container.textContent).toContain('You accepted this list. The next scan uses it.')
    expect(button('This is correct', b.container)).toBeNull()
  })
})

const tracker = (over: Partial<TrackerHealth> = {}): TrackerHealth => ({ tracker_host: 'a.example', torrents: 5, working: 2, problems: 0, unregistered: 3, silent: 0, healthy: true, hold: 'share', held: 3, since: at(-60), until: at(140), can_release: true, released: false, ...over })
describe('tracker hold', () => {
  it('has no release button while the tracker has problems, and no note for one that works', async () => {
    const { container } = await wrap(<TrackerHolds trackers={[tracker({ hold: 'unhealthy', healthy: false, problems: 9, can_release: false }), tracker({ tracker_host: 'fine.example', hold: null, held: 0 })]} onChanged={() => undefined} />)
    expect(container.textContent).toContain('Has problems: a.example.')
    expect(button('Release hold', container)).toBeNull()
    expect(container.textContent).not.toContain('fine.example')
  })
  it('folds a long row of notes, all of them still there', async () => {
    const many = Array.from({ length: 16 }, (_, i) => tracker({ tracker_host: `t${i}.example` }))
    const { container } = await wrap(<TrackerHolds trackers={many} onChanged={() => undefined} />)
    expect(container.querySelector('summary')!.textContent).toBe('14 more trackers on hold: t2.example, t3.example, t4.example …')
    expect(container.querySelectorAll('.callout')).toHaveLength(16)
    expect(container.querySelectorAll('details .callout')).toHaveLength(14)
    const three = await wrap(<TrackerHolds trackers={many.slice(0, 3)} onChanged={() => undefined} />)
    expect(three.container.querySelector('details')).toBeNull()
  })
  it('lists every tracker with its counts', async () => {
    const { container } = await render(<TrackerTable trackers={[tracker(), tracker({ tracker_host: 'b.example', torrents: 214, working: 205, problems: 3, unregistered: 4, silent: 2, hold: null, held: 0, until: null })]} />)
    const rows = [...container.querySelectorAll('tbody tr')].map((x) => [...x.querySelectorAll('td')].map((d) => d.textContent))
    expect(rows[1]).toEqual(['b.example214 torrents', 'Works', '205', '3', '4', '2', '0'])
    expect(rows[0].slice(0, 6)).toEqual(['a.example5 torrents', 'On hold', '2', '0', '3', '0'])
  })
  it('releases one tracker after a confirmation', async () => {
    const rel = vi.spyOn(api.unregistered, 'releaseHold').mockResolvedValue({ released: 3 })
    await wrap(<TrackerHolds trackers={[tracker()]} onChanged={() => undefined} />)
    await click(button('Release hold'))
    expect(rel).not.toHaveBeenCalled()
    expect(document.querySelector('dialog')!.textContent).toContain('Releasing removes nothing. The 3 torrents on hold go back to the normal checks, and each one still needs your approval.')
    await click(button('Release hold', document.querySelector('dialog')!))
    expect(rel).toHaveBeenCalledWith('a.example')
  })
  it('shows a released hold without the button, whatever else the server says about it', async () => {
    const { container } = await wrap(<TrackerHolds trackers={[tracker({ released: true, can_release: false })]} onChanged={() => undefined} />)
    expect(container.textContent).toContain('Released, checked again at the next scan.')
    expect(container.textContent).not.toMatch(/until you release/)
    expect(button('Release hold', container)).toBeNull()
  })
})

describe('tracker messages', () => {
  const m = (message: string, tracker_host: string, torrents: number, over: Partial<TrackerMessage> = {}): TrackerMessage => ({ message, message_key: message.toLowerCase(), tracker_host, torrents, torrents_all_trackers: torrents, tracker_class: 'unknown_error', builtin_class: 'unknown_error', mark_id: null, can_mark_removed: true, ...over })
  const rows = [m('Season pack', 'a.example', 23, { torrents_all_trackers: 28 }), m('Season pack', 'b.example', 5, { torrents_all_trackers: 28 }), m('Timed out', 'a.example', 17, { tracker_class: 'tracker_problem', builtin_class: 'tracker_problem', can_mark_removed: false }), m('Pruned', 'a.example', 2, { mark_id: 9, tracker_class: 'unregistered' })]
  const marks = [{ id: 9, message: 'Pruned', message_key: 'pruned', tracker_host: null, meaning: 'removed' as const, created_at: at(-9) }]
  it('shows how many torrents a choice affects before saving, per tracker or for all', async () => {
    const mark = vi.spyOn(api.unregistered, 'mark').mockResolvedValue({} as never)
    const changed = vi.fn()
    await wrap(<MessageLists messages={rows} marks={[]} onChanged={changed} />)
    await click(button('Means removed'))
    const dlg = document.querySelector('dialog')!
    expect(dlg.textContent).toContain('This affects 28 torrents.')
    await click(dlg.querySelectorAll('input[type=radio]')[2])
    expect(dlg.textContent).toContain('This affects 5 torrents.')
    expect(mark).not.toHaveBeenCalled()
    await click(button('Save for 5 torrents', dlg))
    expect(mark).toHaveBeenCalledWith({ message: 'Season pack', meaning: 'removed', tracker_host: 'b.example' })
    expect(changed).toHaveBeenCalled()
  })
  it('never offers "means removed" for a tracker problem', async () => {
    const { container } = await wrap(<MessageLists messages={[rows[2]]} marks={[]} onChanged={() => undefined} />)
    expect(container.textContent).toContain('Tracker problem')
    expect(button('Means removed', container)).toBeNull()
    expect(container.textContent).toContain('Nothing to decide')
  })
  it('undoes a choice', async () => {
    const un = vi.spyOn(api.unregistered, 'unmark').mockResolvedValue(null)
    const { container } = await wrap(<MessageLists messages={rows} marks={marks} onChanged={() => undefined} />)
    expect(container.textContent).toContain('All trackers · 2 torrents in the last scan')
    await click(button('Undo'))
    expect(un).toHaveBeenCalledWith(9)
  })
})

describe('candidate detail', () => {
  it('shows message, first seen, scans and time still needed, and the files', async () => {
    const { container } = await render(<UnregisteredDetail c={cand(1)} now={now} />)
    expect(container.textContent).toContain('“Unregistered torrent”tracker.example.org')
    expect(container.textContent).toContain('2 scansneeds 3 · 1 to go')
    expect(container.textContent).toContain('To rule out an outagein 28 h')
    expect(container.textContent).toContain('Files kept')
    expect(container.textContent).toContain('rules do not apply')
  })
  it('puts the summary of the server on top as it is, with the seeding clock note', async () => {
    const { container } = await render(<SummaryAndNotes c={{ summary: 'Replaced on 3 Dec 2026; waits.', notes: [{ code: 'seeding_clock_reset', message: '2 d counted, 90 d expected.' }] }} />)
    expect(container.querySelector('.summary')!.textContent).toBe('Replaced on 3 Dec 2026; waits.')
    expect(container.textContent).toContain('The seeding clock looks reset. 2 d counted, 90 d expected.')
  })
  const state = { reasons: [], client_name: 'Deluge', status: 'waiting' as const, shares_data_with_vanished: [], reappeared_at: null, removal_confirmed: null }
  it('explains a missing tracker', async () => {
    const { container } = await render(<StateNotes c={{ ...state, reasons: [{ code: 'no_tracker_host', message: '' }] }} />)
    expect(container.textContent).toMatch(/No tracker reported\. Deluge names no tracker.*remove it by hand in Deluge, or exclude it here/)
  })
  it('gives the end of the wait for a vanished torrent: the latest one', async () => {
    const v = (name: string, h: number) => ({ client_id: 1, client_name: 'Deluge', hash: name, name, last_seen_at: at(-6), hold_until: at(h) })
    const { container } = await render(<StateNotes c={{ ...state, shares_data_with_vanished: [v('A', 18), v('B', 20)] }} />)
    const end = new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(at(20)))
    expect(container.textContent).toContain(`Waits until ${end}.`)
    expect(container.querySelectorAll('li')).toHaveLength(2)
  })
  it('explains a torrent that came back, and an unconfirmed removal', async () => {
    const a = await render(<StateNotes c={{ ...state, reappeared_at: at(-20) }} />)
    expect(a.container.textContent).toMatch(/This torrent came back\..*earlier approval no longer counts.*grace period starts again/)
    const b = await render(<StateNotes c={{ ...state, status: 'done', removal_confirmed: false }} />)
    expect(b.container.textContent).toContain('Not confirmed yet.')
    const c = await render(<StateNotes c={state} />)
    expect(c.container.textContent).toBe('')
  })
})

describe('setting', () => {
  const s = { clean_unregistered: false, unregistered_min_scans: 3, unregistered_min_hours: 48, unregistered_auto: 'off' as const, outage_hold_expires: false, outage_hold_days: 14 }
  it('explains itself while off, and saves switch and minimums', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue({} as never)
    const { container } = await wrap(<UnregisteredForm s={s} onSaved={() => undefined} />)
    expect(container.textContent).toMatch(/Seed time, ratio and grace rules do not apply here: the tracker no longer has the torrent/)
    expect(container.querySelectorAll('input[type=number]')).toHaveLength(0)
    await click(container.querySelector('input[type=checkbox]'))
    await type(container.querySelectorAll('input[type=number]')[1], '72')
    await click(button('Save', container))
    expect(update).toHaveBeenCalledWith({ clean_unregistered: true, unregistered_min_scans: 3, unregistered_min_hours: 72, unregistered_auto: 'off', outage_hold_expires: false })
  })
  it('refuses minimums the server would refuse', async () => {
    const update = vi.spyOn(api.settings, 'update')
    const { container } = await wrap(<UnregisteredForm s={{ ...s, clean_unregistered: true }} onSaved={() => undefined} />)
    await type(container.querySelectorAll('input[type=number]')[0], '1')
    await click(button('Save', container))
    expect(container.textContent).toContain('A whole number from 2 to 100.')
    expect(update).not.toHaveBeenCalled()
  })
})

describe('video files that were never imported', () => {
  const pack = cand(1, { kind: 'superseded', unregistered: null, planned_action: 'remove_with_data', delete_data: true, reclaimable_bytes: 4 * GB, size_bytes: 4 * GB, unaccounted_files: 2 })
  it('are named on top of the detail', async () => {
    const { container } = await render(<NeverImported c={pack} />)
    expect(container.querySelector('.callout')!.className).toContain('tone-danger')
    expect(container.textContent).toMatch(/This torrent holds 2 video files that were never imported\. They may be your only copy\. Approving deletes them/)
    const none = await render(<NeverImported c={cand(2)} />)
    expect(none.container.textContent).toBe('')
  })
  it('are named in the confirmation of one, and in what the owner ticks', async () => {
    const o = verbConfirm('approve', [pack])!
    const { container } = await render(o.body)
    expect(container.textContent).toMatch(/holds 2 video files that were never imported\. They may be your only copy\. Approving deletes them/)
    expect(o.acknowledge).toBe('I understand that 4 GiB of files will be deleted, including videos that were never imported.')
  })
  it('are named per torrent in the confirmation of several', async () => {
    const o = verbConfirm('approve', [pack, cand(2), cand(3, { unaccounted_files: 1 })])!
    const { container } = await render(o.body)
    expect(container.textContent).toContain('2 of these torrents hold video files that were never imported.')
    expect([...container.querySelectorAll('.callout li')].map((x) => x.textContent)).toEqual(['T1: 2 video files', 'T3: 1 video file, files stay'])
  })
  it('are repeated when the owner chooses to delete the files too', async () => {
    const { container } = await render(filesChoiceConfirm(cand(3, { unaccounted_files: 1 }), true).body)
    expect(container.textContent).toContain('This torrent holds 1 video file that was never imported.')
  })
  it('never suggests that a removal can be taken back', async () => {
    const { container } = await render(verbConfirm('approve', [cand(2)])!.body)
    expect(container.textContent).toContain('ArrJanitor cannot put a removed torrent back.')
  })
})
