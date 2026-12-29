import { describe, expect, it } from 'vitest'
import { friendlyMessage, invalidHostHelp } from '../api/client'
import { failureHint, replanSummary, runSummary, staleNote, statusHelp, upTo, REASON_LABEL, reasonTone, humanizeMessage, resultLabel, shortGroup, EVENT_LABEL, fileSizesUnknownText } from './labels'
import type { Run } from '../api/types'

describe('friendlyMessage', () => {
  it('explains invalid_host with the allowed-hosts variable', () => {
    expect(friendlyMessage('invalid_host', 'Host header not allowed')).toContain('ARRJANITOR_ALLOWED_HOSTS')
    expect(invalidHostHelp('tower.local')).toContain('"tower.local"')
  })
  it('keeps other server messages', () => {
    expect(friendlyMessage('conflict', 'name already used')).toBe('name already used')
  })
})

describe('failureHint', () => {
  it('says media-server failures keep every torrent', () => {
    expect(failureHint({ source_kind: 'media_server', source_id: 1, name: 'Plex', error: 'refused' })).toMatch(/stays kept/)
  })
  it('recognises a failed file-list fetch', () => {
    expect(failureHint({ source_kind: 'client', source_id: 2, name: 'qBit', error: 'file list fetch failed: timeout' })).toMatch(/file lists/)
  })
  it('points arr failures at the instance test', () => {
    expect(failureHint({ source_kind: 'arr', source_id: 3, name: 'Sonarr', error: 'HTTP 401' })).toMatch(/Instances/)
  })
})


describe('statusHelp', () => {
  it('says what happens to an eligible candidate in each mode', () => {
    expect(statusHelp('eligible', 'report')).toMatch(/Report-only mode: nothing will be done/)
    expect(statusHelp('eligible', 'manual')).toMatch(/Pending approval/)
    expect(statusHelp('eligible', 'auto')).toMatch(/Automatic mode: its action runs in the next scan/)
    expect(statusHelp('eligible', 'manual')).not.toMatch(/Report/)
  })
})

describe('runSummary', () => {
  const stats = { torrents_seen: 340, arr_grabbed: 300, superseded: 0, eligible: 0, waiting: 0, actions_planned: 0, actions_ok: 0, actions_failed: 0, actions_dry_run: 0, bytes_reclaimable: 0, bytes_freed: 0, evaluated: true, kept_by_media_server: 0, waiting_for_indexing: 0, cross_seeds: 0, actions_aborted: 0 }
  const run = (s: Partial<typeof stats>) => ({ stats: { ...stats, ...s }, failures: [] }) as unknown as Run
  it('does not present a partial run as a clean library', () => {
    expect(runSummary(run({ evaluated: false }))).toBe('Not evaluated (partial run) · 340 torrents seen')
    const r = { ...run({ evaluated: false }), failures: [{ source_kind: 'media_server', source_id: 1, name: 'Plex', error: 'refused' }] } as unknown as Run
    expect(runSummary(r)).toBe('Not evaluated (partial run): Plex could not be read · 340 torrents seen')
    expect(runSummary(r)).not.toMatch(/superseded/)
  })
  it('counts torrents kept by a media server and held for indexing', () => {
    expect(runSummary(run({ superseded: 5, kept_by_media_server: 9, waiting_for_indexing: 2 }))).toMatch(/9 kept by media server · 2 waiting for file-list indexing/)
  })
  it('counts group members not attempted, only when there are some', () => {
    expect(runSummary(run({ actions_ok: 1, actions_failed: 1, actions_aborted: 2 }))).toMatch(/1 actions OK, 1 failed · 2 not attempted/)
    expect(runSummary(run({ actions_ok: 1 }))).not.toMatch(/not attempted/)
  })
  it('shows cross-seeds next to the grabbed count, only when there are some', () => {
    expect(runSummary(run({ cross_seeds: 4 }))).toMatch(/^340 torrents seen · 300 grabbed by Sonarr\/Radarr · 4 cross-seeds · /)
    expect(runSummary(run({ cross_seeds: 1 }))).toMatch(/· 1 cross-seed · /)
    expect(runSummary(run({}))).not.toMatch(/cross-seed/)
  })
})

describe('replanSummary', () => {
  it('names the moves with status labels', () => {
    expect(replanSummary({ 'eligible -> pending_approval': 30 })).toBe('Queue updated: 30 Eligible → Pending approval.')
    expect(replanSummary({})).toBe('The queue needed no changes.')
  })
})

describe('staleNote', () => {
  const now = Date.UTC(2026, 11, 27, 12)
  const run = (evaluated: boolean) => ({ stats: { evaluated } }) as unknown as Run
  it('is empty after an evaluated run', () => {
    expect(staleNote({ last_run: run(true), evaluated_at: null }, now)).toBeNull()
  })
  it('dates the kept list after a partial run', () => {
    expect(staleNote({ last_run: run(false), evaluated_at: new Date(now - 3 * 3_600_000).toISOString() }, now)).toBe('as of the last evaluated run, 3 h ago')
  })
})

describe('possible linked copies (SPEC 6.4)', () => {
  it('shows "up to" only when part of the space is uncertain', () => {
    expect(upTo(1610612736, 0)).toBe('1.5 GiB')
    expect(upTo(1610612736, 536870912)).toBe('up to 1.5 GiB')
  })
  it('labels the reason as a warning', () => {
    expect(REASON_LABEL.possible_linked_copy).toBe('Possible linked copy: data kept')
    expect(reasonTone('possible_linked_copy')).toBe('warn')
  })
})

describe('cross-seed cleanup (SPEC 5.6)', () => {
  it('labels the new reason codes', () => {
    expect(REASON_LABEL.superseded_cross_seed).toBe('Superseded cross-seed')
    expect(REASON_LABEL.group_waiting).toBe('Waiting for torrents with the same data')
    expect(REASON_LABEL.cross_seed_unmatched).toBe('Cross-seed: not every file matched')
    expect(REASON_LABEL.cross_seed_parent_not_superseded).toBe('Cross-seed: original not superseded')
    expect(REASON_LABEL.group_incomplete).toBe('Group not complete this run')
    expect(reasonTone('superseded_cross_seed')).toBe('accent')
    expect(reasonTone('group_waiting')).toBe('warn')
    expect(reasonTone('group_incomplete')).toBe('muted')
  })
  it('replaces raw enum values in server messages', () => {
    expect(humanizeMessage("All safety checks of rule 'Default' passed; action: remove_with_data; may not free space")).toBe(
      "All safety checks of rule 'Default' passed; action: Remove torrent and data; may not free space",
    )
    expect(humanizeMessage('original X is not superseded: still_current')).toBe('original X is not superseded: still in use by the library')
    expect(humanizeMessage('action: pause; tag the torrent; my_unknown_word stays')).toBe('action: Pause; tag the torrent; my_unknown_word stays')
  })
})

describe('group labels', () => {
  it('words results and the new event', () => {
    expect(resultLabel('dry_run')).toBe('Dry run')
    expect(resultLabel('aborted')).toBe('Stopped')
    expect(resultLabel('something_new')).toBe('something_new')
    expect(EVENT_LABEL.group_aborted).toBe('Group stopped')
    expect(shortGroup('g-7f3a91c2e4')).toBe('g-7f3a91…')
    expect(shortGroup('g-1')).toBe('g-1')
  })
})

describe('unread clients and unusable file lists', () => {
  it('labels both reasons as warnings', () => {
    expect(REASON_LABEL.unread_client_data_kept).toBe('Data kept: an unread client may use it')
    expect(REASON_LABEL.file_list_unusable).toBe('File list unusable: data never deleted')
    expect(reasonTone('unread_client_data_kept')).toBe('warn')
    expect(reasonTone('file_list_unusable')).toBe('warn')
  })
})

describe('fileSizesUnknownText', () => {
  it('counts unknown sizes and is empty at 0', () => {
    expect(fileSizesUnknownText(1)).toBe('1 file size unknown; asked again every scan')
    expect(fileSizesUnknownText(3)).toBe('3 file sizes unknown; asked again every scan')
    expect(fileSizesUnknownText(0)).toBeNull()
  })
})

describe('humanizeMessage for the audit log', () => {
  it('replaces status and trigger codes, and leaves names alone', () => {
    expect(humanizeMessage('daily_check run started (mode manual)')).toBe('daily check run started (mode manual)')
    expect(humanizeMessage('Some_Show.S01: pending_approval -> not_superseded')).toBe('Some_Show.S01: pending approval -> not superseded')
  })
})
