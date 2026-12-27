// Callout wording about other torrents with the same data (SPEC 6.4 sharing and possible linked copies, 5.6 X9 data
// groups). Every sentence follows from API fields or the hardlinks setting; nothing is assumed.
import type { Candidate } from '../api/types'
import { formatDate } from './format'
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

/** Why a client was not read in the run (SPEC 6.4b: `reason` is "disabled" or "removed"). */
export function unreadReasonText(reason: string): string {
  if (reason === 'disabled') return 'disabled'
  if (reason === 'removed') return 'removed; its torrents are remembered for 30 days'
  return reason
}

export interface UnreadNote {
  title: string
  /** one line per client: "Transmission (disabled): Name A, Name B" */
  lines: string[]
  text: string
  hint: string | null
}

/** SPEC 6.4b: torrents of a disabled or recently removed client may use the same files, so the data is kept. */
export function unreadNote(c: Pick<Candidate, 'decision' | 'reasons' | 'shares_data_with_unread_clients'>): UnreadNote | null {
  const xs = c.shares_data_with_unread_clients
  if (!xs.length) return null
  const byClient = new Map<number, { name: string; reason: string; seen: string | null; torrents: string[] }>()
  for (const x of xs) {
    const e = byClient.get(x.client_id) ?? { name: x.client_name, reason: x.reason, seen: null, torrents: [] }
    e.torrents.push(x.name)
    if (x.last_seen_at && (!e.seen || x.last_seen_at > e.seen)) e.seen = x.last_seen_at
    byClient.set(x.client_id, e)
  }
  const groups = [...byClient.values()]
  const lines = groups.map((g) => `${g.name} (${unreadReasonText(g.reason)}${g.seen ? `; last seen ${formatDate(g.seen)}` : ''}): ${g.torrents.join(', ')}`)
  const skipped = c.decision === 'keep' || c.reasons.some((r) => r.code === 'cross_seed_skipped')
  const one = xs.length === 1
  const why = `ArrJanitor did not read ${groups.length === 1 ? 'this client' : 'these clients'} in the latest run, so it cannot tell whether ${one ? 'that torrent still uses' : 'those torrents still use'} these files.`
  const text = `${why} ${skipped ? 'This torrent is skipped, per the cross-seed policy.' : 'The data is kept; only this torrent is removed.'}`
  const hints: string[] = []
  if (groups.some((g) => g.reason === 'disabled')) hints.push('Enable a disabled client again (Download clients) so the next scan can check it, or delete it if it is gone for good.')
  if (groups.some((g) => g.reason === 'removed')) hints.push('After 30 days a removed client is forgotten and no longer holds the data back. Add it again if it still exists.')
  const hint = hints.length ? hints.join(' ') : null
  return { title: groups.length === 1 && xs.length === 1 ? 'A torrent in another client may use this data.' : 'Torrents in other clients may use this data.', lines, text, hint }
}

/** SPEC 4.4/6.4: the client gave no usable file list; the data of such a torrent is never deleted. */
export function fileListNote(c: Pick<Candidate, 'reasons' | 'client_name'>): string | null {
  const r = c.reasons.find((x) => x.code === 'file_list_unusable')
  if (!r) return null
  return `${c.client_name} gave no usable file list for this torrent, so ArrJanitor cannot see which files it shares with other torrents. Its data is never deleted; only the torrent itself can be removed. ArrJanitor asks for the list again on every scan.`
}
