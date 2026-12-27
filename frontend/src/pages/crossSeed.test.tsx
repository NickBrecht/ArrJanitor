import { afterEach, describe, expect, it } from 'vitest'
import { CrossSeedBadge } from '../components/ui'
import { RouterProvider } from '../lib/router'
import { render } from '../test/render'
import { CrossSeedParents, DataGroup, LinkedCopies, UnreadClients } from './CandidateDetail'

afterEach(() => {
  document.body.innerHTML = ''
})

const parent = (name: string, superseded: boolean, present = true) => ({ client_id: 1, client_name: 'Deluge', hash: 'ab'.repeat(20), name, present, superseded })

describe('cross-seed UI (SPEC 5.6)', () => {
  it('shows the badge with its explanation', async () => {
    const { container, unmount } = await render(<CrossSeedBadge />)
    const b = container.querySelector('.badge')!
    expect(b.textContent).toBe('Cross-seed')
    expect(b.getAttribute('title')).toContain('Not grabbed by Sonarr/Radarr')
    await unmount()
  })
  it('lists the originals with superseded and removed state', async () => {
    const c = { cross_seed_parents: [parent('Show.S01E01-GRP', true, false), parent('Show.S01E02-GRP', true)] }
    const { container, unmount } = await render(<CrossSeedParents c={c} />)
    const rows = [...container.querySelectorAll('.parent-list li')].map((li) => li.textContent)
    expect(rows).toEqual(['Show.S01E01-GRP · Deluge Superseded Removed', 'Show.S01E02-GRP · Deluge Superseded'])
    expect(container.textContent).toContain('all of them are superseded')
    const one = await render(<CrossSeedParents c={{ cross_seed_parents: [parent('A-GRP', true)] }} />)
    expect(one.container.textContent).toContain('it is superseded')
    await one.unmount()
    await unmount()
  })
  it('says which original blocks an unproven cross-seed', async () => {
    const c = { cross_seed_parents: [parent('Movie.2020-GRP', false)] }
    const { container, unmount } = await render(<CrossSeedParents c={c} />)
    expect(container.textContent).toContain('Not superseded')
    expect(container.textContent).toContain('only when every one of them is superseded (1 is not)')
    await unmount()
  })
})

describe('data group in the detail (CandidateOut.data_group)', () => {
  const member = (over: Record<string, unknown>) => ({ client_id: 1, client_name: 'Deluge', hash: 'cd'.repeat(20), name: 'Movie.2020-XSEED', candidate_id: 29, status: 'waiting' as const, eligible_at: null, waits_for: false, present: true, ...over })
  const self = { name: 'Movie.2020-GRP', client_name: 'Deluge', status: 'waiting' as const, eligible_at: null }
  it('names the member the group waits for', async () => {
    const c = { ...self, reasons: [{ code: 'group_waiting' as const, message: 'waiting for 1 torrent(s)' }], data_group: [member({ waits_for: true, eligible_at: '2027-01-05T13:00:00Z' })] }
    const { container, unmount } = await render(<RouterProvider><DataGroup c={c} /></RouterProvider>)
    expect(container.querySelector('h3')!.textContent).toBe('Removed together')
    expect(container.textContent).toContain('This torrent is ready, but waits for Movie.2020-XSEED, eligible')
    expect(container.textContent).toContain('(the group waits for this one)')
    expect(container.querySelector('a')!.getAttribute('href')).toBe('/candidates?status=all&id=29')
    await unmount()
  })
  it('shows members that are not candidates or not in the client, and nothing without a group', async () => {
    const c = { ...self, status: 'eligible' as const, reasons: [], data_group: [member({ candidate_id: null, status: null, present: false })] }
    const { container, unmount } = await render(<RouterProvider><DataGroup c={c} /></RouterProvider>)
    expect(container.textContent).toContain('Not a candidate')
    expect(container.textContent).toContain('no longer in the client')
    expect(container.querySelector('a')).toBeNull()
    await unmount()
    const empty = await render(<RouterProvider><DataGroup c={{ ...self, reasons: [], data_group: [] }} /></RouterProvider>)
    expect(empty.container.textContent).toBe('')
    await empty.unmount()
  })
})

describe('linked-copy callout in the detail (D4)', () => {
  const X = 'ef'.repeat(20)
  const c = {
    client_id: 1, client_name: 'Deluge', delete_data: true, reclaimable_uncertain: false, possible_linked_copies: [X], shares_data_with: [], shares_data_with_other_clients: [], reasons: [], planned_action: 'remove_with_data' as const,
    data_group: [{ client_id: 1, client_name: 'Deluge', hash: X, name: 'Kestrel.Falls.2022-XSEED', candidate_id: 3, status: 'waiting' as const, eligible_at: null, waits_for: false, present: true }],
  }
  it('a group member with the setting off says the data is deleted once, never "you declared"', async () => {
    const { container, unmount } = await render(<RouterProvider><LinkedCopies c={c} hardlinks={false} /></RouterProvider>)
    expect(container.textContent).toContain('Removed together.')
    expect(container.textContent).toContain('so the data is deleted once, when the last of them is removed')
    expect(container.textContent).not.toContain('declared')
    expect(container.textContent).not.toContain('May not free space')
    await unmount()
  })
})

describe('unread clients callout (SPEC 6.4b)', () => {
  it('lists each client with why it is unread, and is absent without sharers', async () => {
    const xs = [
      { client_id: 3, client_name: 'Transmission', hash: 'cd'.repeat(20), name: 'Show.S01-ALT', reason: 'disabled' },
      { client_id: -4, client_name: 'Old Deluge', hash: 'ef'.repeat(20), name: 'Show.S01', reason: 'removed' },
    ]
    const { container, unmount } = await render(<UnreadClients c={{ decision: 'eligible', reasons: [], shares_data_with_unread_clients: xs }} />)
    const items = [...container.querySelectorAll('li')].map(li => li.textContent)
    expect(items).toEqual(['Transmission (disabled): Show.S01-ALT', 'Old Deluge (removed; its torrents are remembered for 30 days): Show.S01'])
    expect(container.textContent).toContain('The data is kept')
    await unmount()
    const empty = await render(<UnreadClients c={{ decision: 'eligible', reasons: [], shares_data_with_unread_clients: [] }} />)
    expect(empty.container.textContent).toBe('')
    await empty.unmount()
  })
})
