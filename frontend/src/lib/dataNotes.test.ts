import { describe, expect, it } from 'vitest'
import { linkedCopyNote, sharingNote, showMayNotFree, type NoteInput } from './dataNotes'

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
    // setting off: never "you declared", whatever the flags say (QA D4)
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
