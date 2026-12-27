// Callout wording about other torrents with the same data (SPEC 6.4 sharing and possible linked copies, 5.6 X9 data
// groups). Every sentence follows from API fields or the hardlinks setting; nothing is assumed.
import type { Candidate } from '../api/types'
import type { Tone } from './labels'

export type NoteInput = Pick<Candidate, 'client_id' | 'delete_data' | 'reclaimable_uncertain' | 'possible_linked_copies' | 'shares_data_with' | 'shares_data_with_other_clients' | 'data_group' | 'reasons' | 'planned_action'>

export interface Note {
  tone: Tone
  title: string
  /** the hashes the sentence is about (same client unless stated) */
  hashes: string[]
  text: string
  /** add a link to Rules -> Global safety */
  rulesLink: boolean
}

const has = (n: number) => (n === 1 ? 'has' : 'have')
const inGroup = (c: NoteInput, clientId: number, hash: string) => c.data_group.some((m) => m.hash === hash && m.client_id === clientId)

/** `hardlinks`: the `cross_seeds_use_hardlinks` setting, null while unknown. */
export function linkedCopyNote(c: NoteInput, hardlinks: boolean | null): Note | null {
  const copies = c.possible_linked_copies
  if (!copies.length) return null
  const grouped = copies.filter((h) => inGroup(c, c.client_id, h))
  const outside = copies.filter((h) => !grouped.includes(h))
  if (c.delete_data) {
    if (c.reclaimable_uncertain && hardlinks === true) {
      const hs = outside.length ? outside : copies
      return {
        tone: 'warn',
        title: 'May not free space.',
        hashes: hs,
        text: `${has(hs.length)} the same files in another folder. You declared that your cross-seeds use hardlinks or copies, so the data is deleted; if ${hs.length === 1 ? 'it is a hardlink' : 'they are hardlinks'}, the space is freed only when ${hs.length === 1 ? 'that torrent is' : 'those torrents are'} removed too.`,
        rulesLink: false,
      }
    }
    if (grouped.length)
      return {
        tone: 'info',
        title: 'Removed together.',
        hashes: grouped,
        text: `${has(grouped.length)} the same files in another folder and ${grouped.length === 1 ? 'is' : 'are'} removed in the same run as this torrent, so the data is deleted once, when the last of them is removed.`,
        rulesLink: false,
      }
    return { tone: 'info', title: 'Possible linked copy.', hashes: copies, text: `${has(copies.length)} the same files in another folder. The data is deleted.`, rulesLink: false }
  }
  const kept = c.reasons.some((r) => r.code === 'possible_linked_copy')
  return {
    tone: 'info',
    title: 'Possible linked copy.',
    hashes: copies,
    text: `${has(copies.length)} the same files in another folder. ${
      kept ? 'It may be a symlinked cross-seed, so the data is kept: only this torrent is removed, or it is skipped, per the cross-seed policy.' : 'This action does not delete data.'
    }${kept && hardlinks === false ? ' If your cross-seed tool uses hardlinks or copies, change this in' : ''}`,
    rulesLink: kept && hardlinks === false,
  }
}

/** Torrents that use the same files by path (same client) or by name and size (another client). */
export function sharingNote(c: NoteInput): string | null {
  const all = [...c.shares_data_with.map((hash) => ({ client_id: c.client_id, hash })), ...c.shares_data_with_other_clients]
  if (!all.length) return null
  if (c.delete_data && all.every((s) => inGroup(c, s.client_id, s.hash))) return 'They are removed in the same run, so the data is deleted once, when the last of them is removed.'
  if (c.reasons.some((r) => r.code === 'cross_seed_skipped')) return 'This torrent is skipped, per the cross-seed policy; nothing is removed.'
  if (!c.delete_data && c.planned_action === 'remove_keep_data') return 'Only this torrent is removed; the data stays for the other torrents.'
  if (!c.delete_data) return 'This action does not delete data.'
  return 'The data is deleted.'
}

/** The "May not free space" badge: only when the API flags it and hardlinks are declared. */
export const showMayNotFree = (c: Pick<Candidate, 'reclaimable_uncertain'>, hardlinks: boolean | null) => c.reclaimable_uncertain && hardlinks === true
