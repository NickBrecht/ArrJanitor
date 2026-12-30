// SPEC 5.9: trackers whose site cannot be checked, because working torrents were not found there on three days in a row.
import { api } from '../api/endpoints'
import type { Candidate, CandidateStatus, Pair } from '../api/types'
import { useApi } from './useApi'

export const CANNOT_CHECK = 'Cannot be checked'
export const CANNOT_CHECK_TEXT = 'ArrJanitor could not test the search on this site, so there is no second opinion. Nothing changes for you: these torrents ask you as before.'
/** An older answer, from when the search still worked, counts for some days. */
export const CANNOT_CHECK_NOW = 'ArrJanitor can no longer test the search on this site, so there is no new second opinion. Nothing changes for you: these torrents ask you as before.'

/** The server's reason without the words that the badge already says. */
export function whyNot(p: Pick<Pair, 'problem'>): string {
  const s = (p.problem ?? '').replace(/^cannot be checked:\s*/i, '')
  return s && s[0].toUpperCase() + s.slice(1)
}

/** The latest look at the site failed at its own test: only then is it worth asking about the tracker. */
export const testFailed = (c: Pick<Candidate, 'listing'>) => c.listing?.checks[0]?.cause === 'control_failed'

/** Without Prowlarr the list of pairs is an error, so that is asked first. */
export async function uncheckable(): Promise<Pair[]> {
  const p = await api.prowlarr.get()
  return p?.enabled ? (await api.prowlarr.pairs()).filter((x) => x.cannot_check) : []
}

/** Tracker host -> its pair. Empty while loading and when it could not be read: the note only explains. */
export function useUncheckable(enabled: boolean): Map<string, Pair> {
  const q = useApi(uncheckable, [], { enabled })
  return new Map((q.data ?? []).map((p) => [p.tracker_host, p]))
}

const OPEN: CandidateStatus[] = ['waiting', 'eligible', 'pending_approval']
/** Trackers that cannot be checked and have unregistered torrents that are not decided yet, with how many. */
export async function affectedTrackers(): Promise<{ host: string; torrents: number }[]> {
  const out = await Promise.all((await uncheckable()).map(async (p) => ({ host: p.tracker_host, torrents: (await api.candidates.list({ kind: 'unregistered', tracker_host: p.tracker_host, status: OPEN, page: 1, page_size: 1 })).total })))
  return out.filter((x) => x.torrents > 0)
}
