import { describe, expect, it } from 'vitest'
import type { Candidate, ClientListHold, TrackerHealth, TrackerMessage } from '../api/types'
import { pendingRevocation, revocationShort, revocationText } from './approvalScope'
import { eligibility } from './eligibility'
import { allowedVerbs, candidateHeadline, EVENT_LABEL, failureHint, REASON_LABEL, reasonTone, runSummary, statusHelp, statusLabel } from './labels'
import { acceptLabel, affected, CLEAN_UNREGISTERED_HELP, filesPlan, groupMessages, listHoldCause, listHoldTitle, NO_SEEDING_RULES, persistence, releaseHelp, trackerHoldText, trackersHelp, trackerState, unaccountedText, undecided } from './unregistered'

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
    expect(filesPlan(c({ reasons: [{ code: 'unregistered_data_kept', message: 'The data is kept: no arr grabbed it' }] })).why).toBe('No arr grabbed it')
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
  const h = (over: Partial<TrackerHealth> = {}): TrackerHealth => ({ tracker_host: 'a.example', torrents: 60, working: 20, problems: 0, unregistered: 40, silent: 0, healthy: true, hold: 'share', held: 40, since: at(-60), until: null, can_release: true, released: false, ...over })
  const text = (over: Partial<TrackerHealth>) => trackerHoldText(h(over)).join(' ')
  it('a tracker with problems: counts, waiting time from the beginning, approvals withdrawn', () => {
    const t = text({ hold: 'unhealthy', healthy: false, problems: 14, working: 23, unregistered: 2, silent: 1, torrents: 40, held: 2 })
    expect(t).toContain('a.example has problems: 14 of 40 torrents report errors and 23 work.')
    expect(t).toContain('cannot tell a deleted torrent from a tracker problem now, so 2 torrents wait.')
    expect(t).toMatch(/waiting time starts from the beginning\. Approvals given before are withdrawn/)
  })
  it('a client that has just started', () => {
    expect(text({ hold: 'unhealthy', healthy: null, held: 1 })).toMatch(/have no answer yet, probably because the client has just started\. .* so 1 torrent waits\./)
  })
  it('a small tracker, the only torrent of one, a large part, and a burst', () => {
    const until = at(8 * 24)
    expect(text({ torrents: 5, working: 4, unregistered: 1, held: 1, until })).toMatch(/^1 of your 5 torrents on a\.example is reported as deleted\. With so few torrents there, ArrJanitor cannot tell a deleted torrent from a tracker problem\. 1 torrent waits until .*, or until you release it\.$/)
    expect(text({ torrents: 1, working: 0, unregistered: 1, held: 1, until })).toMatch(/^No other torrent shows that a\.example works/)
    expect(text({})).toMatch(/^40 of your 60 torrents on a\.example are reported as deleted\. That is a large part of them.* 40 torrents wait until the tracker is fine again or you release it\./)
    expect(text({ hold: 'burst', torrents: 900, until })).toMatch(/^Many torrents on a\.example were reported as deleted within a short time/)
  })
  it('says why fewer torrents are on hold than reported', () => {
    expect(text({ held: 38 })).toContain('2 more are reported as deleted but not on hold: reported longer ago, or released by you.')
    expect(text({})).not.toContain('not on hold')
  })
  it('names the state of a tracker', () => {
    expect([h({ healthy: false, hold: 'unhealthy' }), h({ healthy: null }), h(), h({ released: true }), h({ hold: null })].map((x) => trackerState(x).label)).toEqual(['Has problems', 'No answer yet', 'On hold', 'Released', 'Works'])
    expect(trackersHelp({ outage_hold_expires: true, outage_hold_days: 14 })).toMatch(/9 or fewer of your others work is always held, for 14 days or until you release it\.$/)
    expect(trackersHelp({ outage_hold_expires: false, outage_hold_days: 14 })).toMatch(/is always held until the tracker is fine again or you release it\. On such a small tracker that can take for ever\.$/)
    expect(trackersHelp(null)).toMatch(/is always held\.$/)
  })
  it('says what releasing does', () => {
    expect(releaseHelp(38)).toBe('Releasing removes nothing. The 38 torrents on hold go back to the normal checks, and each one still needs your approval.')
    expect(releaseHelp(1)).toMatch(/The torrent on hold goes back to the normal checks and still needs your approval/)
  })
})

describe('tracker messages', () => {
  const m = (message: string, tracker_host: string | null, torrents: number, over: Partial<TrackerMessage> = {}): TrackerMessage => ({ message, message_key: message.toLowerCase(), tracker_host, torrents, torrents_all_trackers: torrents, tracker_class: 'unknown_error', builtin_class: 'unknown_error', mark_id: null, can_mark_removed: true, ...over })
  it('is one entry per text, with the most torrents first', () => {
    const [a, b] = groupMessages([m('X', 'a.example', 2), m('Season pack', 'a.example', 23, { torrents_all_trackers: 25 }), m('Season pack', 'b.example', 5, { torrents_all_trackers: 25 })])
    expect([a.message, a.torrents, a.hosts.length, b.message]).toEqual(['Season pack', 25, 2, 'X']) // three torrents say it on both trackers
    expect(affected(a, null)).toBe(25)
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
    for (const code of ['no_tracker_host', 'vanished_sharer', 'unregistered_not_persistent', 'unregistered_tracker_hold', 'unregistered_tracker_unhealthy', 'unaccounted_files', 'unregistered_other_trackers', 'unregistered_not_confirmed'] as const) {
      expect(REASON_LABEL[code]).toBeTruthy()
      expect(reasonTone(code)).toBe('warn')
    }
    expect(EVENT_LABEL.client_list_held).toBe('Client list on hold')
    expect([EVENT_LABEL.tracker_hold_started, EVENT_LABEL.tracker_hold_ended, EVENT_LABEL.removal_confirmed]).toEqual(['Tracker on hold', 'Tracker hold ended', 'Removal checked'])
    expect(statusHelp('pending_approval', 'auto', 'superseded', true)).toMatch(/needs your approval, in automatic mode too/)
  })
  it('puts the blocking reason under the status', () => {
    const c = (code: string) => ({ reasons: [{ code, message: '' }], media_server_checks: [] }) as unknown as Candidate
    expect(candidateHeadline(c('unregistered_tracker_hold'))).toBe('On hold: the tracker may have a problem')
    expect(candidateHeadline(c('no_tracker_host'))).toBe('No tracker reported')
  })
  it('offers approval of an unregistered torrent in automatic mode, never in report mode', () => {
    expect(allowedVerbs('pending_approval', 'auto', true)).toContain('approve')
    expect(allowedVerbs('pending_approval', 'auto')).not.toContain('approve')
    expect(allowedVerbs('pending_approval', 'report', true)).not.toContain('approve')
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
  const r = { at: at(-1), cause: 'vanished_sharer', in_advance: false, message: '', from_action: 'remove_with_data' as const, to_action: null }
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

describe('approval withdrawn for other causes', () => {
  it.each([['tracker_hold', /tracker has problems, or reported many/], ['other_kind', /reason for removing this torrent changed/]])('%s', (cause, words) => {
    const r = { at: at(-1), cause, in_advance: false, message: '', from_action: 'remove_keep_data' as const, to_action: null }
    expect(pendingRevocation({ status: 'waiting', approval_revoked: r })).toBe(r)
    expect(revocationText(r)).toMatch(/^Your approval was withdrawn/)
    expect(revocationShort(r)).toMatch(words)
  })
})

describe('video files that were never imported (SPEC 5.8)', () => {
  it('counts them, or says that it is not known', () => {
    expect(unaccountedText({ unaccounted_files: 2, reasons: [] })).toBe('This torrent holds 2 video files that were never imported.')
    expect(unaccountedText({ unaccounted_files: 1, reasons: [] })).toBe('This torrent holds 1 video file that was never imported.')
    expect(unaccountedText({ unaccounted_files: 0, reasons: [{ code: 'unaccounted_files', message: '' }] })).toMatch(/not known whether every video file/)
    expect(unaccountedText({ unaccounted_files: 0, reasons: [] })).toBeNull()
  })
})
