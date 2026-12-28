import { describe, expect, it } from 'vitest'
import type { Candidate, ClientListHold, TrackerMessage } from '../api/types'
import { pendingRevocation, revocationShort, revocationText } from './approvalScope'
import { eligibility } from './eligibility'
import { allowedVerbs, candidateHeadline, EVENT_LABEL, failureHint, REASON_LABEL, reasonTone, runSummary, statusHelp, statusLabel } from './labels'
import { acceptLabel, affected, CLEAN_UNREGISTERED_HELP, filesPlan, groupMessages, listHoldCause, listHoldTitle, NO_SEEDING_RULES, persistence, releaseHelp, trackerHoldText, undecided } from './unregistered'

const H = 3_600_000
const now = Date.UTC(2026, 11, 28, 12)
const at = (h: number) => new Date(now + h * H).toISOString()
const u = (over = {}) => ({ tracker_host: 'tracker.example.org', message: 'Unregistered torrent', since: at(-20), scans: 2, required_scans: 3, confirmed_from: at(28), data_choice: 'keep' as const, delete_data_chosen: null, ...over })

describe('how long a tracker has to say it', () => {
  it('needs the scans and the hours', () => {
    expect(persistence(u(), now)).toMatchObject({ scansLeft: 1, hoursLeft: 28, done: false, text: '1 more scan and 1 d 4 h still needed' })
    expect(persistence(u({ scans: 9 }), now).text).toBe('1 d 4 h still needed')
    expect(persistence(u({ scans: 1, confirmed_from: at(-1) }), now).text).toBe('2 more scans still needed')
  })
  it('is done only when both are reached', () => {
    expect(persistence(u({ scans: 3, confirmed_from: at(-1) }), now)).toMatchObject({ done: true, text: 'Seen long enough' })
  })
})

describe('what happens to the files, and why', () => {
  const c = (over: Partial<Candidate>) => ({ delete_data: false, reasons: [], unregistered: u(), ...over }) as Candidate
  it('deletes only what was replaced, or what the owner chose', () => {
    expect(filesPlan(c({ delete_data: true, unregistered: u({ data_choice: 'delete' }) }))).toMatchObject({ deleted: true, label: 'Files deleted too', why: expect.stringContaining('replaced all of them') })
    expect(filesPlan(c({ delete_data: true, unregistered: u({ delete_data_chosen: true }) })).why).toBe('You chose to delete the files too.')
  })
  it("gives the server's reason for keeping", () => {
    expect(filesPlan(c({ reasons: [{ code: 'unregistered_data_kept', message: 'never imported' }] }))).toEqual({ deleted: false, label: 'Files kept', why: 'never imported' })
    expect(filesPlan(c({ unregistered: u({ data_choice: 'keep_required' }) })).why).toBe('Something still uses these files.')
    expect(filesPlan(c({ unregistered: u({ data_choice: 'delete', delete_data_chosen: false }) })).why).toBe('You chose to keep the files.')
  })
})

describe('holds', () => {
  const hold = (over: Partial<ClientListHold> = {}): ClientListHold => ({ reason: 'list_dropped', known: 3400, listed: 412, missing: 2988, since: at(-1), last_seen_at: at(0), accepted: false, can_accept: true, ...over })
  it('names both counts of an untrusted list, for every reason', () => {
    expect(listHoldTitle('Deluge', hold())).toBe('Deluge listed only 412 of 3,400 torrents.')
    expect(listHoldTitle('Deluge', hold({ reason: 'list_empty', listed: 0 }))).toBe('Deluge listed no torrents, but ArrJanitor knows 3,400 torrents.')
    expect(listHoldTitle('Deluge', hold({ reason: 'daemon_changed' }))).toMatch(/different server/)
    expect(listHoldTitle('Deluge', hold({ reason: 'list_unstable' }))).toMatch(/keeps changing/)
    expect(listHoldCause({ reason: 'list_unstable' })).toMatch(/still starting/)
    expect(listHoldCause({ reason: 'daemon_changed' })).toMatch(/which server/)
  })
  it('the button repeats the number', () => {
    expect(acceptLabel({ listed: 412 })).toBe('This is correct, accept 412 torrents')
    expect(acceptLabel({ listed: 1 })).toBe('This is correct, accept 1 torrent')
    expect(acceptLabel({ listed: 0 })).toBe('This is correct, accept an empty list')
  })
  it('explains a tracker hold and its end', () => {
    const h = { tracker_host: 'a.example', unregistered: 41, total: 52, held: 41, kind: 'share', until: null }
    expect(trackerHoldText(h)).toMatch(/^41 of your 52 torrents on a\.example are reported as deleted\..*fewer than half/)
    expect(trackerHoldText(h)).not.toMatch(/not on hold/)
    expect(trackerHoldText({ ...h, kind: 'burst', until: at(24) })).toMatch(/^41 torrents on a\.example were reported as deleted within one day\..*The hold ends on .* if nothing new turns up/)
  })
  it('says why fewer torrents are on hold than reported', () => {
    const h = { tracker_host: 'a.example', unregistered: 41, total: 52, held: 38, kind: 'share', until: null }
    expect(trackerHoldText(h)).toContain('3 of them are not on hold, because you released them before.')
    expect(trackerHoldText({ ...h, held: 30, kind: 'burst', until: at(24) })).toContain('11 more on this tracker are not on hold: reported earlier, or released by you.')
  })
  it('says what releasing does', () => {
    expect(releaseHelp(38)).toBe('Releasing removes nothing. The 38 torrents on hold go back to the normal checks, and each one still needs your approval.')
    expect(releaseHelp(1)).toMatch(/The torrent on hold goes back to the normal checks and still needs your approval/)
  })
})

describe('tracker messages', () => {
  const m = (message: string, tracker_host: string | null, torrents: number, over: Partial<TrackerMessage> = {}): TrackerMessage => ({ message, message_key: message.toLowerCase(), tracker_host, torrents, tracker_class: 'unknown_error', builtin_class: 'unknown_error', mark_id: null, can_mark_removed: true, ...over })
  it('is one entry per text, with the most torrents first', () => {
    const [a, b] = groupMessages([m('X', 'a.example', 2), m('Season pack', 'a.example', 23), m('Season pack', 'b.example', 5)])
    expect([a.message, a.torrents, a.hosts.length, b.message]).toEqual(['Season pack', 28, 2, 'X'])
    expect(affected(a, null)).toBe(28)
    expect(affected(a, 'b.example')).toBe(5)
  })
  it('stays undecided while one tracker has no choice yet', () => {
    const one = groupMessages([m('P', 'a.example', 1, { mark_id: 3, tracker_class: 'unregistered' }), m('P', 'b.example', 1)])[0]
    expect(undecided(one).map((h) => h.host)).toEqual(['b.example'])
    expect(undecided(groupMessages([m('T', 'a.example', 1, { tracker_class: 'tracker_problem', builtin_class: 'tracker_problem' })])[0])).toEqual([])
  })
})

describe('labels for the new states', () => {
  it('has words for every new reason and event', () => {
    for (const code of ['no_tracker_host', 'vanished_sharer', 'unregistered_not_persistent', 'unregistered_tracker_hold', 'unregistered_other_trackers', 'unregistered_not_confirmed'] as const) {
      expect(REASON_LABEL[code]).toBeTruthy()
      expect(reasonTone(code)).toBe('warn')
    }
    expect(EVENT_LABEL.client_list_held).toBe('Client list on hold')
  })
  it('puts the blocking reason under the status', () => {
    const c = (code: string) => ({ reasons: [{ code, message: '' }], media_server_checks: [] }) as unknown as Candidate
    expect(candidateHeadline(c('unregistered_tracker_hold'))).toBe('On hold: the tracker may have a problem')
    expect(candidateHeadline(c('no_tracker_host'))).toBe('No tracker reported')
  })
  it('offers approval of an unregistered torrent in automatic mode, never in report mode', () => {
    expect(allowedVerbs('pending_approval', 'auto', 'unregistered')).toContain('approve')
    expect(allowedVerbs('pending_approval', 'auto')).not.toContain('approve')
    expect(allowedVerbs('pending_approval', 'report', 'unregistered')).not.toContain('approve')
    expect(statusHelp('pending_approval', 'auto', 'unregistered')).toMatch(/only if you approve it, in automatic mode too/)
  })
  it('does not call them superseded', () => {
    expect(statusLabel('not_superseded', 'unregistered')).toBe('No longer unregistered')
    expect(statusLabel('not_superseded')).toBe('Not superseded')
  })
  it('says that seeding rules do not apply', () => {
    expect(NO_SEEDING_RULES).toMatch(/do not apply.*no longer has the torrent/)
    expect(CLEAN_UNREGISTERED_HELP).toMatch(/only after you approve it/)
  })
  it('counts them in the run summary, and unconfirmed removals', () => {
    const run = { failures: [], stats: { evaluated: true, torrents_seen: 9, arr_grabbed: 8, superseded: 1, eligible: 0, waiting: 0, unregistered: 5, removals_unconfirmed: 1 } } as never
    expect(runSummary(run)).toMatch(/5 unregistered · 1 removal not confirmed yet/)
  })
  it('explains a run stopped by an untrusted list', () => {
    expect(failureHint({ source_kind: 'client', source_id: 1, name: 'Deluge', error: 'x', code: 'list_dropped' })).toMatch(/cannot be trusted, so nothing was changed/)
  })
})

describe('approval withdrawn because a torrent with the same files vanished', () => {
  const r = { at: at(-1), cause: 'vanished_sharer', from_action: 'remove_with_data' as const, to_action: null }
  it('is shown while the candidate waits', () => {
    expect(pendingRevocation({ status: 'waiting', approval_revoked: r })).toBe(r)
    expect(pendingRevocation({ status: 'skipped', approval_revoked: r })).toBeNull()
    expect(revocationText(r)).toMatch(/approval was withdrawn: a torrent with the same files disappeared/)
    expect(revocationShort(r)).toBe(revocationText(r))
  })
})

describe('eligibility without a tracker', () => {
  it('never promises a date', () => {
    expect(eligibility({ decision: 'waiting', eligibleAt: null, supersededAt: at(-500), rule: null, seedH: 900, ratio: 2, now, noTracker: true }).value).toBe('Not automatically')
  })
})
