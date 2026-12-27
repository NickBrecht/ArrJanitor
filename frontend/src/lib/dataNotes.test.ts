import { describe, expect, it } from 'vitest'
import { formatDate } from './format'
import { fileListNote, linkedCopyNote, sharingNote, showMayNotFree, unreadNote, unreadReasonText, type NoteInput } from './dataNotes'

const X = 'ab'.repeat(20)
const Y = 'cd'.repeat(20)
const member = (hash: string, client_id = 1) => ({ client_id, client_name: 'Deluge', hash, name: hash.slice(0, 4), candidate_id: 7, status: 'waiting' as const, eligible_at: null, waits_for: false, present: true })
const base: NoteInput = {
  client_id: 1,
  delete_data: true,
  reclaimable_uncertain: false,
  possible_linked_copies: [X],
  shares_data_with: [],
  shares_data_with_other_clients: [],
  data_group: [],
  reasons: [],
  planned_action: 'remove_with_data',
}
const cand = (group: boolean, uncertain: boolean): NoteInput => ({ ...base, reclaimable_uncertain: uncertain, data_group: group ? [member(X)] : [] })

describe('linked-copy callout: hardlinks setting x data group x uncertain', () => {
  const cases: [boolean, boolean, boolean, string, RegExp][] = [
    // setting on, group, uncertain: the API flags it and hardlinks are declared
    [true, true, true, 'May not free space.', /You declared that your cross-seeds use hardlinks/],
    [true, true, false, 'Removed together.', /removed in the same run as this torrent, so the data is deleted once, when the last of them is removed/],
    [true, false, true, 'May not free space.', /if it is a hardlink, the space is freed only when that torrent is removed too/],
    [true, false, false, 'Possible linked copy.', /^has the same files in another folder\. The data is deleted\.$/],
    // setting off: never "you declared", whatever the flags say
    [false, true, true, 'Removed together.', /the data is deleted once, when the last of them is removed/],
    [false, true, false, 'Removed together.', /the data is deleted once, when the last of them is removed/],
    [false, false, true, 'Possible linked copy.', /^has the same files in another folder\. The data is deleted\.$/],
    [false, false, false, 'Possible linked copy.', /^has the same files in another folder\. The data is deleted\.$/],
  ]
  for (const [on, group, uncertain, title, text] of cases) {
    it(`setting ${on ? 'on' : 'off'}, ${group ? 'in a group' : 'no group'}, ${uncertain ? 'uncertain' : 'certain'}`, () => {
      const n = linkedCopyNote(cand(group, uncertain), on)!
      expect(n.title).toBe(title)
      expect(n.text).toMatch(text)
      if (!on) expect(n.text).not.toMatch(/declared/)
      expect(n.rulesLink).toBe(false)
    })
  }
  it('setting unknown (still loading) never claims a declaration', () => {
    expect(linkedCopyNote(cand(false, true), null)!.title).toBe('Possible linked copy.')
  })
  it('a group with a copy outside it names the outside copy when space is uncertain', () => {
    const c = { ...base, possible_linked_copies: [X, Y], data_group: [member(X)], reclaimable_uncertain: true }
    expect(linkedCopyNote(c, true)!.hashes).toEqual([Y])
    expect(linkedCopyNote(c, false)!).toMatchObject({ title: 'Removed together.', hashes: [X] })
  })
  it('data kept for a possible symlink: the Rules link only while the setting is off', () => {
    const kept = { ...base, delete_data: false, planned_action: 'remove_keep_data' as const, reasons: [{ code: 'possible_linked_copy' as const, message: '' }] }
    expect(linkedCopyNote(kept, false)).toMatchObject({ rulesLink: true, text: expect.stringContaining('It may be a symlinked cross-seed, so the data is kept') })
    expect(linkedCopyNote(kept, true)!.rulesLink).toBe(false)
    expect(linkedCopyNote(kept, null)!.rulesLink).toBe(false)
    expect(linkedCopyNote({ ...kept, reasons: [] }, false)!.text).toBe('has the same files in another folder. This action does not delete data.')
  })
  it('nothing without linked copies', () => {
    expect(linkedCopyNote({ ...base, possible_linked_copies: [] }, true)).toBeNull()
  })
})

describe('sharing callout and the May not free space badge', () => {
  const sh = (over: Partial<NoteInput>): NoteInput => ({ ...base, possible_linked_copies: [], shares_data_with: [Y], ...over })
  it('a whole group removed together deletes the data once', () => {
    expect(sharingNote(sh({ data_group: [member(Y)] }))).toBe('They are removed in the same run, so the data is deleted once, when the last of them is removed.')
    expect(sharingNote(sh({ shares_data_with: [], shares_data_with_other_clients: [{ client_id: 2, client_name: 'qBittorrent', hash: X }], data_group: [member(X, 2)] }))).toMatch(/deleted once/)
  })
  it('keeps or skips per the policy, from the fields', () => {
    expect(sharingNote(sh({ delete_data: false, planned_action: 'remove_keep_data' }))).toBe('Only this torrent is removed; the data stays for the other torrents.')
    expect(sharingNote(sh({ delete_data: false, planned_action: null, reasons: [{ code: 'cross_seed_skipped', message: '' }] }))).toBe('This torrent is skipped, per the cross-seed policy; nothing is removed.')
    expect(sharingNote(sh({ delete_data: false, planned_action: 'tag' }))).toBe('This action does not delete data.')
    expect(sharingNote(sh({ shares_data_with: [] }))).toBeNull()
  })
  it('badge only when the API flags it and hardlinks are declared', () => {
    expect(showMayNotFree({ reclaimable_uncertain: true }, true)).toBe(true)
    expect(showMayNotFree({ reclaimable_uncertain: true }, false)).toBe(false)
    expect(showMayNotFree({ reclaimable_uncertain: true }, null)).toBe(false)
    expect(showMayNotFree({ reclaimable_uncertain: false }, true)).toBe(false)
  })
})

describe('unread clients (SPEC 6.4b) and unusable file lists', () => {
  const u = (client_id: number, client_name: string, reason: string, name: string, last_seen_at: string | null = null) => ({ client_id, client_name, hash: name, name, reason, last_seen_at })
  const c = (xs: ReturnType<typeof u>[], over: Partial<Parameters<typeof unreadNote>[0]> = {}) => ({ decision: 'eligible' as const, reasons: [], shares_data_with_unread_clients: xs, ...over })
  it('names the client, why it is unread and the torrents; data kept', () => {
    const n = unreadNote(c([u(3, 'Transmission', 'disabled', 'A-ALT'), u(3, 'Transmission', 'disabled', 'B-ALT')]))!
    expect(n.title).toBe('Torrents in other clients may use this data.')
    expect(n.lines).toEqual(['Transmission (disabled): A-ALT, B-ALT'])
    expect(n.text).toMatch(/The data is kept; only this torrent is removed\.$/)
    expect(n.text).toMatch(/^ArrJanitor did not read this client in the latest run, so it cannot tell whether those torrents still use/)
    expect(n.hint).toMatch(/^Enable a disabled client again/)
    expect(n.hint).not.toMatch(/30 days/)
  })
  it('a removed client is remembered for 30 days', () => {
    const n = unreadNote(c([u(-4, 'Old Deluge', 'removed', 'A')]))!
    expect(n.title).toBe('A torrent in another client may use this data.')
    expect(n.lines).toEqual(['Old Deluge (removed; its torrents are remembered for 30 days): A'])
    expect(n.text).toMatch(/whether that torrent still uses these files/)
    expect(n.hint).toMatch(/^After 30 days a removed client is forgotten/)
  })
  it('two clients: plural wording and both hints', () => {
    const n = unreadNote(c([u(3, 'Transmission', 'disabled', 'A-ALT'), u(-4, 'Old Deluge', 'removed', 'A')]))!
    expect(n.text).toMatch(/did not read these clients/)
    expect(n.hint).toMatch(/Enable a disabled client again.*After 30 days/)
  })
  it('dates each client by its latest last-seen time, nothing when null', () => {
    const a = '2026-12-18T10:00:00Z', b = '2026-12-20T10:00:00Z'
    const n = unreadNote(c([u(3, 'Transmission', 'disabled', 'A', a), u(3, 'Transmission', 'disabled', 'B', b), u(-4, 'Old Deluge', 'removed', 'C')]))!
    expect(n.lines).toEqual([`Transmission (disabled; last seen ${formatDate(b)}): A, B`, 'Old Deluge (removed; its torrents are remembered for 30 days): C'])
  })
  it('skipped per policy, and nothing without unread sharers', () => {
    expect(unreadNote(c([u(3, 'Transmission', 'disabled', 'A')], { decision: 'keep' }))!.text).toMatch(/This torrent is skipped, per the cross-seed policy\.$/)
    expect(unreadNote(c([]))).toBeNull()
    expect(unreadReasonText('something_else')).toBe('something_else')
  })
  it('explains an unusable file list only when the reason is present', () => {
    expect(fileListNote({ client_name: 'qBittorrent', reasons: [{ code: 'file_list_unusable', message: 'file 3 has no name' }] })).toMatch(/^qBittorrent gave no usable file list for this torrent.*Its data is never deleted/)
    expect(fileListNote({ client_name: 'qBittorrent', reasons: [] })).toBeNull()
  })
})
