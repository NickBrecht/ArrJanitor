import { act } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import { MASK, type Candidate, type Dashboard, type Indexer, type Logging, type Pair, type Prowlarr, type Rule, type Settings, type WouldRemove } from '../api/types'
import { FeedbackProvider } from '../components/feedback'
import { ListingInfo } from '../components/ListingInfo'
import { WaitInfo } from '../components/WaitInfo'
import { copyText } from '../lib/copy'
import { AppContext, type AppCtx } from '../lib/ctx'
import { RouterProvider } from '../lib/router'
import { click, render, type } from '../test/render'
import { AutomaticPage } from './Automatic'
import { filesChoiceConfirm, verbConfirm } from './candidateActions'
import { CandidatesPage } from './Candidates'
import { LogTargetForm } from './Logging'
import { PairList, ProwlarrForm } from './Prowlarr'
import { RulesPage } from './Rules'
import { UnregisteredForm } from './Unregistered'

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  window.history.replaceState({}, '', '/')
})
const at = (h: number) => new Date(Date.now() + h * 3_600_000).toISOString()
const wrap = (ui: React.ReactNode, app: Partial<AppCtx> = {}) => render(<RouterProvider><AppContext.Provider value={{ mode: 'manual', dashboard: null, refreshDashboard: () => undefined, ...app } as AppCtx}><FeedbackProvider>{ui}</FeedbackProvider></AppContext.Provider></RouterProvider>)
const button = (text: string, root: ParentNode = document) => [...root.querySelectorAll('button')].find((b) => b.textContent!.trim().includes(text)) ?? null
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })
const pick = async (el: Element | null, value: string) => act(async () => {
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(el, value)
  el!.dispatchEvent(new Event('change', { bubbles: true }))
})
const byLabel = (c: ParentNode, text: string) => { const l = [...c.querySelectorAll('label')].find((x) => x.textContent!.startsWith(text))!; return (l.htmlFor ? document.getElementById(l.htmlFor) : l.querySelector('input'))! }
const check = (verdict: string, h: number) => ({ checked_at: at(-h), verdict, cause: null, indexer_name: 'Private HD', message: `answer ${verdict}` })
const cand = (id: number, over: object = {}) =>
  ({
    id, name: `T${id}`, client_name: 'Deluge', kind: 'unregistered', requires_approval: true, status: 'pending_approval', planned_action: 'remove_keep_data', delete_data: false, size_bytes: 1024 ** 3, reclaimable_bytes: 0, superseded_at: at(-90), eligible_at: null, unaccounted_files: 0, rare: false, seeders: null, tracker_host: 'a.example',
    unmet: [], reasons: [{ code: 'unregistered_data_kept', message: 'Nothing proves otherwise.' }], media: [], media_server_checks: [], shares_data_with: [], shares_data_with_other_clients: [], possible_linked_copies: [], data_group: [], approval: null, advance_approval: null, approval_revoked: null, listing: null, auto_removal: null,
    unregistered: { tracker_host: 'a.example', message: 'Unregistered torrent', since: at(-90), scans: 80, required_scans: 3, confirmed_from: at(-40), data_choice: 'keep', delete_data_chosen: null }, ...over,
  }) as unknown as Candidate

describe('Prowlarr connection', () => {
  const p: Prowlarr = { url: 'http://prowlarr:9696', api_key: MASK, enabled: true, verify_tls: true, timeout_s: 30, searches_per_day: 10, last_ok_at: at(-1), last_error: null, created_at: at(-99), updated_at: at(-9) }
  it('explains itself, checks the input, and tests unsaved values', async () => {
    const test = vi.spyOn(api.prowlarr, 'test').mockResolvedValue({ ok: true, message: 'Connected to Prowlarr 2.0', version: '2.0' })
    const { container } = await wrap(<ProwlarrForm p={null} onSaved={() => undefined} />)
    expect(container.textContent).toMatch(/It never removes anything by itself, and nothing changes when Prowlarr does not answer/)
    await click(button('Test', container))
    expect(container.textContent).toContain('Enter the API key.')
    expect(test).not.toHaveBeenCalled()
    await type(byLabel(container, 'URL'), 'http://prowlarr:9696/')
    await type(byLabel(container, 'API key'), 'abc')
    await click(button('Test', container))
    expect(test).toHaveBeenCalledWith({ url: 'http://prowlarr:9696', api_key: 'abc', enabled: true, verify_tls: true, timeout_s: 30, searches_per_day: 10 })
    expect(container.textContent).toContain('Connection OK. Connected to Prowlarr 2.0')
  })
  it('keeps the saved key, but not for another address', async () => {
    const save = vi.spyOn(api.prowlarr, 'save').mockResolvedValue(p)
    const { container } = await wrap(<ProwlarrForm p={p} onSaved={() => undefined} />)
    await type(byLabel(container, 'Searches per day'), '1')
    await click(button('Save', container))
    expect(container.textContent).toContain('A whole number from 2 to 500.')
    await type(byLabel(container, 'Searches per day'), '20')
    await click(button('Save', container))
    expect(save).toHaveBeenCalledWith(expect.objectContaining({ api_key: MASK, searches_per_day: 20 }))
    await type(byLabel(container, 'URL'), 'http://other:9696')
    await click(button('Save', container))
    expect(save).toHaveBeenCalledTimes(1)
    expect(container.textContent).toContain('enter the API key again')
  })
  it('shows that it could not be asked, and that scans go on', async () => {
    const { container } = await wrap(<ProwlarrForm p={{ ...p, last_error: 'Timed out' }} onSaved={() => undefined} />)
    expect(container.textContent).toContain('Prowlarr could not be asked. Timed out. Scans go on without it.')
  })
})

describe('pairs of trackers and sites', () => {
  const ix: Indexer[] = [{ id: 1, name: 'Private HD', enabled: true, healthy: true, problem: null, hosts: [], searches_24h: 4 }, { id: 2, name: 'Other', enabled: true, healthy: false, problem: 'login failed', hosts: [], searches_24h: 0 }]
  const pair = (over: Partial<Pair>): Pair => ({ tracker_host: 'a.example', torrents: 12, indexer_id: 1, indexer_name: 'Private HD', state: 'confirmed', problem: null, cannot_check: false, last_checked_at: null, ...over })
  it('asks about a suggestion instead of using it', async () => {
    const put = vi.spyOn(api.prowlarr, 'pair').mockResolvedValue(pair({}))
    const { container } = await wrap(<PairList pairs={[pair({ state: 'suggested' })]} indexers={ix} limit={10} onChanged={() => undefined} />)
    expect(container.textContent).toMatch(/Suggestion.*Not used until you confirm it.*Is it Private HD\?/)
    await click(button('No', container))
    expect(put).toHaveBeenCalledWith('a.example', null)
    await click(button('Yes', container))
    expect(put).toHaveBeenLastCalledWith('a.example', 1)
  })
  it('changes, tests, and shows searches and problems', async () => {
    const put = vi.spyOn(api.prowlarr, 'pair').mockResolvedValue(pair({}))
    const testPair = vi.spyOn(api.prowlarr, 'testPair').mockResolvedValue({ ok: true, by_hash: true, message: 'Found one of your working torrents there.' })
    const { container } = await wrap(<PairList pairs={[pair({}), pair({ tracker_host: 'b.example', indexer_id: 2, state: 'proven' }), pair({ tracker_host: 'c.example', indexer_id: null, state: 'none' })]} indexers={ix} limit={10} onChanged={() => undefined} />)
    const rows = [...container.querySelectorAll('.pair-list > li')]
    expect(rows[0].textContent).toContain('4 of 10 searches in the last 24 hours.')
    expect(rows[1].textContent).toContain('login failed')
    expect(button('Test', rows[2])).toBeNull()
    await click(button('Test', rows[0]))
    expect(rows[0].textContent).toContain('Found one of your working torrents there.')
    expect(testPair).toHaveBeenCalledWith('a.example', 1)
    await pick(rows[2].querySelector('select'), '2')
    expect(put).toHaveBeenCalledWith('c.example', 2)
  })
  it('names an indexer that is gone from Prowlarr', async () => {
    const { container } = await wrap(<PairList pairs={[pair({ indexer_id: 9, indexer_name: 'Gone', problem: 'the indexer no longer exists' })]} indexers={ix} limit={10} onChanged={() => undefined} />)
    expect(container.textContent).toContain('Gone (gone from Prowlarr)')
    expect(container.textContent).toContain('the indexer no longer exists')
  })
  it('does not call an indexer gone when Prowlarr gave no list', async () => {
    const { container } = await wrap(<PairList pairs={[pair({})]} indexers={[]} known={false} limit={10} onChanged={() => undefined} />)
    expect(container.querySelector('select')!.selectedOptions[0].textContent!.trim()).toBe('Private HD')
  })
})

describe('log server', () => {
  const l = (over: Partial<Logging> = {}): Logging => ({ local_format: 'text', local_level: 'info', remote: { enabled: false, protocol: 'gelf_udp', host: '', port: 12201, tls: false, verify_tls: true, min_level: 'info', include_names: false }, status: null, ...over })
  it('needs a server only when it is on, and follows the usual port', async () => {
    const update = vi.spyOn(api.logging, 'update').mockResolvedValue(l())
    const { container } = await wrap(<LogTargetForm l={l()} onSaved={() => undefined} />)
    await click(byLabel(container, 'Send events'))
    await click(button('Save', container))
    expect(container.textContent).toContain('Enter the name or address of your log server.')
    expect(container.textContent).not.toContain('Encrypt')
    await pick(container.querySelector('select'), 'syslog_tcp')
    expect((byLabel(container, 'Port') as HTMLInputElement).value).toBe('601')
    await type(byLabel(container, 'Server'), 'logs.example.org')
    await click(byLabel(container, 'Encrypt'))
    await click(button('Save', container))
    expect(update).toHaveBeenCalledWith({ enabled: true, protocol: 'syslog_tcp', host: 'logs.example.org', port: 601, tls: true, verify_tls: true, min_level: 'info', include_names: false })
  })
  it('changes the sentence with the switch for names', async () => {
    const { container } = await wrap(<LogTargetForm l={l()} onSaved={() => undefined} />)
    expect(container.querySelector('.what-is-sent')!.textContent).toContain('Not sent: torrent names')
    await click(byLabel(container, 'Include torrent names'))
    expect(container.querySelector('.what-is-sent')!.textContent).toContain('and also torrent names')
  })
  it('shows the answer of the test, good and bad', async () => {
    const test = vi.spyOn(api.logging, 'test').mockResolvedValueOnce({ ok: true, code: '4f1c09ae', message: 'Sent. UDP does not confirm that it arrived.' }).mockResolvedValueOnce({ ok: false, message: 'Connection refused' }).mockRejectedValueOnce(new ApiError(500, 'internal_error', 'broken'))
    const { container } = await wrap(<LogTargetForm l={l({ remote: { ...l().remote, host: 'logs.example.org' } })} onSaved={() => undefined} />)
    await click(button('Send a test event', container))
    expect(container.textContent).toMatch(/^.*Sent\. UDP does not confirm that it arrived\.\s*Code 4f1c09ae/)
    await click(button('Send a test event', container))
    expect(container.textContent).toContain('It did not work. Connection refused')
    expect(container.querySelector('.test-code')).toBeNull()
    await click(button('Send a test event', container))
    expect(container.textContent).toContain('broken')
    expect(test).toHaveBeenCalledTimes(3)
  })
  it('shows lost events and that Activity still has them', async () => {
    const { container } = await wrap(<LogTargetForm l={l({ status: { queued: 3, sent: 10, dropped: 2, last_sent_at: null, last_error: 'Connection refused', last_error_at: at(-0.1) } })} onSaved={() => undefined} />)
    expect(container.textContent).toMatch(/Events are not getting through\. Connection refused.*10 sent since the start, 3 waiting, 2 lost.*Activity has all of them/)
  })
})

describe('rare torrents', () => {
  const settings = { max_actions_per_run: 20, cross_seed_policy: 'remove_torrent_only', cross_seeds_use_hardlinks: false, clean_cross_seeds: false, clean_unregistered: false, unregistered_min_scans: 3, unregistered_min_hours: 48, unregistered_auto: 'off', protect_rare: false, rare_max_seeders: 3 } as Settings
  const rule = (over: Partial<Rule>): Rule => ({ id: 1, name: 'Default', is_default: true, priority: 1, tracker_patterns: [], min_seed_time_hours: 1, min_ratio: null, seed_requirement: 'any', grace_hours: 1, action: 'remove_with_data', action_tag: null, enabled: true, rare_max_seeders: null, created_at: at(0), updated_at: at(0), ...over })
  async function open(rules: Rule[]) {
    vi.spyOn(api.settings, 'get').mockResolvedValue(settings)
    vi.spyOn(api.rules, 'list').mockResolvedValue(rules)
    vi.spyOn(api.exclusions, 'list').mockResolvedValue([])
    const r = await wrap(<RulesPage />)
    await settle()
    return r
  }
  it('has a global switch and number, "including you"', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue(settings)
    const { container } = await open([rule({})])
    await click(byLabel(container, 'Protect rare torrents'))
    expect(container.textContent).toContain('Including you: 1 means that you are the only one.')
    await type(byLabel(container, 'Rare at this many'), '0')
    const panel = [...container.querySelectorAll('.panel')].find((x) => x.textContent!.startsWith('Global safety'))!
    await click(button('Save', panel))
    expect(update).not.toHaveBeenCalled()
    await type(byLabel(container, 'Rare at this many'), '4')
    await click(button('Save', panel))
    expect(update).toHaveBeenCalledWith(expect.objectContaining({ protect_rare: true, rare_max_seeders: 4 }))
  })
  it('per rule: as for all, an own number, or never', async () => {
    const update = vi.spyOn(api.rules, 'update').mockResolvedValue(rule({}))
    const { container } = await open([rule({ rare_max_seeders: 5 })])
    expect(container.textContent).toContain('Rare: 5 seeders or fewer')
    for (const [value, sent] of [['never', 0], ['global', null], ['own', 5]] as const) {
      await click(button('Edit', container))
      const dlg = document.querySelector('dialog')!
      await pick(byLabel(dlg, 'Ask before removing'), value)
      await click(button('Save', dlg))
      expect(update).toHaveBeenLastCalledWith(1, expect.objectContaining({ rare_max_seeders: sent }))
    }
  })
  it('a torrent that its site still lists is named in the confirmation, too', async () => {
    const listed = cand(1, { listing: { checks: [check('listed', 1)], contradicts: true, next_check_at: null } })
    expect((await render(verbConfirm('approve', [listed])!.body)).container.textContent).toContain("Still listed on the tracker's site. The tracker says it is gone.")
    expect((await render(verbConfirm('approve', [listed, cand(2)])!.body)).container.textContent).toContain("1 torrent still listed on the tracker's site.")
    expect((await render(filesChoiceConfirm(listed, true).body)).container.textContent).toContain('look at the site first')
  })
  it('are named in the confirmation', async () => {
    const o = verbConfirm('approve', [cand(1, { kind: 'superseded', rare: true, seeders: 2 }), cand(2)])!
    expect((await render(o.body)).container.textContent).toMatch(/1 rare torrent\. Others lose one of the few copies\.T1: 2 seeders including you/)
  })
})

describe('candidates', () => {
  async function open(path: string, items: Candidate[], over: Partial<Settings> = {}) {
    window.history.replaceState({}, '', path)
    vi.spyOn(api.settings, 'get').mockResolvedValue({ clean_unregistered: true, cross_seeds_use_hardlinks: false, unregistered_auto: 'show_only', ...over } as Settings)
    vi.spyOn(api.clients, 'list').mockResolvedValue([])
    vi.spyOn(api.rules, 'list').mockResolvedValue([])
    vi.spyOn(api.unregistered, 'trackers').mockResolvedValue([])
    const list = vi.spyOn(api.candidates, 'list').mockResolvedValue({ items, total: items.length, page: 1, page_size: 100 })
    const dashboard = { candidate_counts: {}, unregistered_counts: {}, tracker_holds: [], client_list_holds: [], would_remove: 3, rare: 7 } as unknown as Dashboard
    const r = await wrap(<CandidatesPage />, { dashboard })
    await vi.waitFor(() => expect(list).toHaveBeenCalled())
    await settle()
    return { ...r, list }
  }
  it('show seeders and the rare mark, and filter by it', async () => {
    const { container, list } = await open('/candidates', [cand(1, { kind: 'superseded', unregistered: null, rare: true, seeders: 2 }), cand(2, { kind: 'superseded', unregistered: null, rare: true })])
    expect(container.querySelector('tbody')!.textContent).toContain('number of seeders not known')
    expect(container.querySelector('tbody')!.textContent).toMatch(/Rare.*2 seeders including you/)
    await click([...container.querySelectorAll('.chip')].find((x) => x.textContent === 'Rare7')!)
    expect(list.mock.calls.at(-1)![0]!.rare).toBe(true)
  })
  it('say on the row that the site still lists it', async () => {
    const { container } = await open('/candidates?kind=unregistered', [cand(1, { listing: { checks: [check('listed', 2)], contradicts: true, next_check_at: null } })])
    expect(container.querySelector('tbody .text-danger')!.textContent).toContain("Still listed on the tracker's site.")
  })
  it('lead to the "Show only" list only while it is on', async () => {
    expect((await open('/candidates?kind=unregistered', [])).container.querySelector('.auto-link')!.textContent).toContain('3 torrents would have been removed')
    vi.restoreAllMocks()
    expect((await open('/candidates?kind=unregistered', [], { unregistered_auto: 'off', outage_hold_expires: false, outage_hold_days: 14 })).container.querySelector('.auto-link')).toBeNull()
  })
  it('do not let an unregistered torrent look like a seeding duty', async () => {
    const a = await render(<WaitInfo c={cand(1, { status: 'waiting', unmet: [{ code: 'unregistered_not_persistent', unit: 'scans', have: 2, need: 3, until: null, message: 'reported in 2 of 3 scans' }] })} now={Date.now()} full />)
    expect(a.container.textContent).toMatch(/^You owe no seeding for it\. This wait only makes sure that the tracker is not just having an outage\.Reported in 2 of 3 scans/)
    const l = await render(<WaitInfo c={cand(1, { status: 'waiting', unmet: [{ code: 'unregistered_still_listed', unit: null, have: null, need: null, until: null, message: 'seeding time unknown' }] })} now={Date.now()} full />)
    expect(l.container.textContent).toContain("The tracker's own site still lists it")
    expect(l.container.textContent).not.toMatch(/seeding time/i)
    expect(l.container.textContent).toContain('No date: until the tracker and its site agree')
    const b = await render(<WaitInfo c={cand(1, { kind: 'superseded', status: 'waiting' })} now={Date.now()} full />)
    expect(b.container.textContent).not.toContain('no seeding')
  })
})

describe('evidence in the detail', () => {
  it('lists every answer, newest first, with the meaning on top', async () => {
    const { container } = await render(<ListingInfo c={cand(1, { listing: { checks: [check('absent', 2), check('no_answer', 28), check('absent', 60)], contradicts: false, next_check_at: at(24) } })} />)
    expect(container.querySelector('.callout')!.textContent).toMatch(/Not found on the site, 2 times\..*It is no proof/)
    expect([...container.querySelectorAll('.badge')].map((x) => x.textContent)).toEqual(['Not found', 'No answer', 'Not found'])
    expect(container.textContent).toContain('Looked up again about')
  })
})

describe('"Show only"', () => {
  const ready = cand(1, { listing: { checks: [check('absent', 4), check('absent', 30)], contradicts: false, next_check_at: null }, auto_removal: { ready: true, reasons: [], message: 'It would be removed.', since: at(-4) } })
  const missing = cand(2, { listing: { checks: [check('listed', 4)], contradicts: true, next_check_at: null }, auto_removal: { ready: false, reasons: [{ code: 'auto_not_confirmed', message: 'So far: 0 of 2.' }], message: 'not', since: null } })
  async function open(items: Candidate[], auto = 'show_only', wrong = 0) {
    vi.spyOn(api.settings, 'get').mockResolvedValue({ unregistered_auto: auto } as Settings)
    const list = vi.spyOn(api.candidates, 'list').mockResolvedValue({ items, total: items.length, page: 1, page_size: 25 })
    const r = await wrap(<AutomaticPage />, { dashboard: { would_remove: 1, would_remove_not_yet: 4, would_remove_wrong: wrong } as Dashboard })
    await settle()
    return { ...r, list }
  }
  it('says for each one why it would have gone, and that nothing was removed', async () => {
    const { container, list } = await open([ready])
    expect(container.textContent).toContain('nothing here is removed without your approval')
    const card = container.querySelector('.auto-card')!.textContent!
    expect(card).toMatch(/because:.*The tracker says “Unregistered torrent”.*in 80 scans.*Not found on its site 2 times.*no proof.*no outage.*Its files stay on disk/)
    expect(list.mock.calls[0][0]).toMatchObject({ kind: 'unregistered', would_remove: true })
  })
  it('says for the others what is missing', async () => {
    const { container, list } = await open([missing])
    await click(button('Not yet', container))
    expect(list.mock.calls.at(-1)![0]!.would_remove).toBe(false)
    const card = container.querySelector('.auto-card')!.textContent!
    expect(card).toMatch(/Still listed on the tracker's site.*Still missing:.*Not confirmed twice by the site\. So far: 0 of 2\./)
  })
  it('explains itself when it is off, and asks nothing', async () => {
    const { container, list } = await open([], 'off')
    expect(container.textContent).toContain('Switched off')
    expect(list).not.toHaveBeenCalled()
  })
  it('counts both lists, and puts a wrong one above everything', async () => {
    const { container } = await open([ready], 'show_only', 1)
    expect([...container.querySelectorAll('.tabs button')].map((x) => x.textContent)).toEqual(['Would be removed1', 'Not yet4', 'History'])
    expect(container.querySelector('.callout')!.textContent).toMatch(/1 torrent would have been removed wrongly\..*accepted it again later/)
  })
  it('has a history with what became of each, also while it is off', async () => {
    const row = (id: number, outcome: WouldRemove['outcome'], candidate_id: number | null): WouldRemove => ({ id, name: `R${id}`, outcome, candidate_id, message: `m-${outcome}`, client_name: 'Deluge', hash: 'h', size_bytes: 1, tracker_host: 'a.example', tracker_message: 'Unregistered torrent', reported_since: null, first_at: at(-200), outcome_at: at(-20), evidence: [{ at: at(-201), indexer: 'Private HD', results: 3, same_title: 1 }, { at: at(-230), indexer: 'Private HD', results: 3, same_title: 1 }] })
    const history = vi.spyOn(api.unregistered, 'history').mockResolvedValue({ items: [row(1, 'working_again', null), row(2, 'still_deleted', 9)], total: 2, page: 1, page_size: 25, totals: { working_again: 1, still_deleted: 1 }, wrong: 1, since: at(-200) })
    const { container, list } = await open([], 'off', 1)
    await click(button('History', container))
    await settle()
    expect(history).toHaveBeenCalledWith(1, 25)
    expect(list).not.toHaveBeenCalled()
    expect(container.querySelector('.outcomes .text-danger')!.textContent).toBe('1 works again')
    const [a, b] = container.querySelectorAll('.auto-card')
    expect(a.className).toContain('wrong')
    expect(a.textContent).toMatch(/Works again.*m-working_again.*said “Unregistered torrent”; not found on Private HD 2 times/)
    expect([button('Details', a), !!button('Details', b)]).toEqual([null, true])
  })
  it('copies a name over plain http, too', async () => {
    vi.stubGlobal('navigator', { ...navigator, clipboard: undefined })
    document.execCommand = vi.fn(() => true)
    expect(await copyText('T1')).toBe(true)
    expect(document.querySelector('textarea')).toBeNull()
    vi.unstubAllGlobals()
  })
  it('is chosen under Rules, off or show only, nothing else', async () => {
    const update = vi.spyOn(api.settings, 'update').mockResolvedValue({} as never)
    const { container } = await wrap(<UnregisteredForm s={{ clean_unregistered: true, unregistered_min_scans: 3, unregistered_min_hours: 48, unregistered_auto: 'off', outage_hold_expires: false, outage_hold_days: 14 }} onSaved={() => undefined} />)
    const sel = byLabel(container, 'Remove by itself')
    expect([...sel.querySelectorAll('option')].map((o) => o.textContent)).toEqual(['Off', 'Show only'])
    await pick(sel, 'show_only')
    expect(container.textContent).toMatch(/Nothing is removed by this.*It needs Prowlarr and a confirmed site/)
    await click(button('Save', container))
    expect(update).toHaveBeenCalledWith(expect.objectContaining({ unregistered_auto: 'show_only' }))
  })
})
