// Contract-shaped demo data for the dev-only mock API. Fictional titles and example.* tracker hosts.
import type { WouldRemove, Audit, Candidate, Client, Indexer, Logging, Pair, Prowlarr, MessageMark, TrackerHealth, TrackerHold, TrackerMessage, Exclusion, Instance, Media, MediaServer, MediaServerCheck, Reason, Rule, Run, Settings, Torrent } from '../api/types'
import { MASK } from '../api/types'

const H = 3600_000
const now = Date.now()
export const iso = (msAgo: number) => new Date(now - msAgo).toISOString()

function hash(seed: number): string {
  let x = seed * 2654435761
  let out = ''
  while (out.length < 40) {
    x = (x * 1103515245 + 12345) >>> 0
    out += x.toString(16).padStart(8, '0')
  }
  return out.slice(0, 40)
}

export const settings: Settings = {
  api_key: MASK,
  cross_seed_policy: 'remove_torrent_only',
  cross_seeds_use_hardlinks: false,
  max_actions_per_run: 20,
  mode: 'report',
  scan_interval_minutes: 60,
  scheduler_enabled: true,
  session_ttl_hours: 720,
  file_fetch_batch_size: 100,
  file_fetch_pause_ms: 250,
  file_fetch_max_batches: 10,
  clean_cross_seeds: true, // the demo world has cross-seeds; the real default is off
  clean_unregistered: true, // same here: ids 38 and up; the real default is off
  // The demo shows the features of 2.1; the real defaults are off.
  protect_rare: true,
  rare_max_seeders: 3,
  unregistered_auto: 'show_only',
  full_scan_daily: true,
  recheck_enabled: true,
  recheck_interval_minutes: 180,
  outage_hold_expires: false,
  outage_hold_days: 14,
  daily_check_enabled: true,
  daily_check_time: '04:00',
  unregistered_min_scans: 3,
  unregistered_min_hours: 48,
}

export const instances: Instance[] = [
  { id: 1, name: 'Sonarr', kind: 'sonarr', url: 'http://127.0.0.1:18989', api_key: MASK, enabled: true, verify_tls: true, timeout_s: 30, last_sync_at: iso(0.4 * H), last_error: null, created_at: iso(900 * H), updated_at: iso(48 * H) },
  { id: 2, name: 'Sonarr Anime', kind: 'sonarr', url: 'http://127.0.0.1:18990', api_key: MASK, enabled: true, verify_tls: true, timeout_s: 30, last_sync_at: iso(26 * H), last_error: 'Authentication failed (HTTP 401). Check the API key.', created_at: iso(800 * H), updated_at: iso(30 * H) },
  { id: 3, name: 'Radarr', kind: 'radarr', url: 'http://127.0.0.1:17878', api_key: MASK, enabled: true, verify_tls: true, timeout_s: 30, last_sync_at: iso(0.4 * H), last_error: null, created_at: iso(900 * H), updated_at: iso(48 * H) },
  { id: 4, name: 'Radarr 4K', kind: 'radarr', url: 'http://127.0.0.1:17879', api_key: MASK, enabled: false, verify_tls: true, timeout_s: 30, last_sync_at: null, last_error: null, created_at: iso(200 * H), updated_at: iso(200 * H) },
]

export const clients: Client[] = [
  { id: 1, name: 'Deluge', kind: 'deluge', url: 'http://127.0.0.1:18112', username: null, password: MASK, enabled: true, verify_tls: true, timeout_s: 30, last_sync_at: iso(0.4 * H), last_error: null, file_lists_indexed: 3400, file_lists_total: 3400, created_at: iso(900 * H), updated_at: iso(48 * H) },
  { id: 2, name: 'qBittorrent', kind: 'qbittorrent', url: 'http://127.0.0.1:18080', username: 'admin', password: MASK, enabled: true, verify_tls: true, timeout_s: 30, last_sync_at: iso(0.4 * H), last_error: null, file_lists_indexed: 2000, file_lists_total: 5218, created_at: iso(300 * H), updated_at: iso(300 * H) },
  { id: 3, name: 'Transmission', kind: 'transmission', url: 'http://127.0.0.1:19091', username: 'mock', password: null, enabled: false, verify_tls: true, timeout_s: 30, last_sync_at: null, last_error: null, file_lists_indexed: 0, file_lists_total: 0, created_at: iso(100 * H), updated_at: iso(100 * H) },
]

export const mediaServers: MediaServer[] = [
  { id: 1, name: 'Plex', kind: 'plex', url: 'http://127.0.0.1:32400', token: MASK, enabled: true, verify_tls: true, timeout_s: 60, path_mappings: [{ server_prefix: '/data/media', arr_prefix: '/media' }], last_sync_at: iso(0.4 * H), last_error: null, last_file_count: 18342, created_at: iso(300 * H), updated_at: iso(60 * H) },
]

export const rules: Rule[] = [
  { id: 2, name: 'Private HD tracker', rare_max_seeders: 5, is_default: false, priority: 10, tracker_patterns: ['tracker.private-hd.example', '*.hd-archive.example'], min_seed_time_hours: 720, min_ratio: 1.0, seed_requirement: 'all', grace_hours: 168, action: 'remove_with_data', action_tag: null, enabled: true, created_at: iso(500 * H), updated_at: iso(50 * H) },
  { id: 3, name: 'Anime tracker (tag only)', rare_max_seeders: null, is_default: false, priority: 20, tracker_patterns: ['anime.example.net'], min_seed_time_hours: 72, min_ratio: null, seed_requirement: 'any', grace_hours: 24, action: 'tag', action_tag: 'arrjanitor-superseded', enabled: true, created_at: iso(400 * H), updated_at: iso(400 * H) },
  { id: 4, name: 'Old ratio site', rare_max_seeders: null, is_default: false, priority: 30, tracker_patterns: ['bt.oldsite.example'], min_seed_time_hours: null, min_ratio: 2.0, seed_requirement: 'all', grace_hours: 96, action: 'pause', action_tag: null, enabled: false, created_at: iso(400 * H), updated_at: iso(400 * H) },
  { id: 1, name: 'Default', rare_max_seeders: null, is_default: true, priority: 10000, tracker_patterns: [], min_seed_time_hours: 336, min_ratio: 1.0, seed_requirement: 'any', grace_hours: 96, action: 'remove_with_data', action_tag: null, enabled: true, created_at: iso(900 * H), updated_at: iso(900 * H) },
]

export const exclusions: Exclusion[] = [
  { id: 1, kind: 'label', value: 'keep', note: 'Manual keepers', created_at: iso(700 * H) },
  { id: 2, kind: 'label', value: 'cross-seed', note: null, created_at: iso(700 * H) },
]

const GB = 1024 ** 3
const ep = (series: string, s: number, e: number, title: string) => `${series} - S${String(s).padStart(2, '0')}E${String(e).padStart(2, '0')} - ${title}`

interface Seed {
  name: string
  status: Candidate['status']
  decision: Candidate['decision']
  client: 1 | 2
  instance: number
  rule: number
  size: number
  supersededH: number
  seedH: number | null
  ratio: number | null
  tracker: string | null
  media: { title: string; type: 'episode' | 'movie' }[]
  reasons: Reason[]
  shares?: number
  eligibleInH?: number | null
  result?: string
  plexListed?: boolean
  /** a same-client copy in another folder (possible symlink cross-seed, SPEC 6.4) */
  linked?: boolean
  /** approved while a cross-seed kept the data; that cross-seed is gone, so the action became more destructive and the approval was revoked (SPEC 6.6) */
  revoked?: boolean
  /** SPEC 5.6: a cross-seed and the arr-grabbed torrents ("originals") that prove it */
  parents?: { name: string; present: boolean; superseded: boolean; id?: number }[]
  /** candidate id of a torrent with the same data (same client); removed together (X9) */
  groupWith?: number
  /** SPEC 6.4b: a disabled and a removed client may use the same files (data kept) */
  unread?: boolean
  /** SPEC 4.4: the client gave no usable file list (data never deleted) */
  noFileList?: boolean
  /** SPEC 6.4c: a cross-seed with the same files left its client's list; the approval was withdrawn */
  vanished?: boolean
  /** SPEC 6.6: gone, then listed again this many hours ago */
  reappearedH?: number
  /** SPEC 8.9 */
  note?: string
  /** SPEC 5.8: video files no import accounts for */
  unaccounted?: number
}

const seeds: Seed[] = [
  { name: 'Northern.Lights.2019.1080p.BluRay.x264-GRP', status: 'eligible', decision: 'eligible', client: 1, instance: 3, rule: 1, size: 9.4 * GB, supersededH: 400, seedH: 900, ratio: 1.42, tracker: 'tracker.public.example', media: [{ title: 'Northern Lights (2019)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Passes every safety rule' }, { code: 'report_mode', message: 'Report-only mode: no action taken' }] },
  { name: 'Harbor.City.S02.1080p.WEB-DL.DDP5.1.H.264-GRP', status: 'pending_approval', decision: 'eligible', client: 1, instance: 1, rule: 2, size: 38.7 * GB, supersededH: 300, seedH: 1400, ratio: 3.1, tracker: 'tracker.private-hd.example', media: Array.from({ length: 8 }, (_, i) => ({ title: ep('Harbor City', 2, i + 1, ['Low Tide', 'The Pier', 'Undertow', 'Fog Bank', 'Ballast', 'Riptide', 'Breakwater', 'Landfall'][i]), type: 'episode' as const })), reasons: [{ code: 'eligible', message: 'All 8 episodes replaced; seed time 58 d >= 30 d and ratio 3.10 >= 1.00' }, { code: 'not_approved', message: 'Waiting for approval' }] },
  { name: 'The.Quiet.Orchard.2021.2160p.UHD.BluRay.x265-GRP', status: 'pending_approval', decision: 'eligible', client: 2, instance: 3, rule: 1, size: 54.2 * GB, supersededH: 200, seedH: 2000, ratio: 0.4, tracker: 'tracker.public.example', media: [{ title: 'The Quiet Orchard (2021)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Seed time 83 d >= 14 d (requirement: either)' }, { code: 'cross_seed_data_kept', message: 'Shares data with 1 other torrent; torrent removed, data kept' }, { code: 'not_approved', message: 'Waiting for approval' }], shares: 1 },
  { name: 'Dust.and.Copper.S01E04.720p.HDTV.x264-GRP', status: 'pending_approval', decision: 'eligible', client: 1, instance: 1, rule: 1, size: 1.3 * GB, supersededH: 150, seedH: 500, ratio: 2.2, tracker: 'tracker.public.example', media: [{ title: ep('Dust and Copper', 1, 4, 'Assay'), type: 'episode' }], reasons: [{ code: 'eligible', message: 'Seed time 20 d >= 14 d' }, { code: 'not_approved', message: 'Waiting for approval' }] },
  { name: 'Paper.Moons.2017.1080p.WEB-DL.DD5.1.H264-GRP', status: 'waiting', decision: 'waiting', client: 1, instance: 3, rule: 2, size: 6.8 * GB, supersededH: 40, seedH: 300, ratio: 0.31, tracker: 'tracker.private-hd.example', media: [{ title: 'Paper Moons (2017)', type: 'movie' }], reasons: [{ code: 'grace_not_elapsed', message: 'Superseded 40 h ago; grace is 7 d' }, { code: 'seed_time_not_met', message: 'Seed time 12 d 12 h < 30 d' }, { code: 'ratio_not_met', message: 'Ratio 0.31 < 1.00' }], eligibleInH: 18 * 24 },
  { name: 'Iron.Valley.S03E01-E02.1080p.WEB.h264-GRP', status: 'waiting', decision: 'waiting', client: 2, instance: 2, rule: 3, size: 3.1 * GB, supersededH: 6, seedH: 20, ratio: 0.1, tracker: 'anime.example.net', media: [{ title: ep('Iron Valley', 3, 1, 'Ember'), type: 'episode' }, { title: ep('Iron Valley', 3, 2, 'Forge'), type: 'episode' }], reasons: [{ code: 'grace_not_elapsed', message: 'Superseded 6 h ago; grace is 24 h' }, { code: 'seed_time_not_met', message: 'Seed time 20 h < 3 d' }], eligibleInH: 52 },
  { name: 'Glass.Harbour.2015.720p.BluRay.x264-GRP', status: 'waiting', decision: 'waiting', client: 1, instance: 3, rule: 1, size: 4.4 * GB, supersededH: 120, seedH: null, ratio: null, tracker: null, media: [{ title: 'Glass Harbour (2015)', type: 'movie' }], reasons: [{ code: 'seed_data_unknown', message: 'Download client reports no seed time or ratio' }], eligibleInH: null },
  { name: 'Harbor.City.S01E03.1080p.WEB.h264-GRP', status: 'approved', decision: 'eligible', client: 1, instance: 1, rule: 1, size: 2.2 * GB, supersededH: 500, seedH: 900, ratio: 1.1, tracker: 'tracker.public.example', media: [{ title: ep('Harbor City', 1, 3, 'Drift'), type: 'episode' }], reasons: [{ code: 'eligible', message: 'Seed time 37 d >= 14 d' }] },
  { name: 'Lantern.Street.S01.720p.HDTV-GRP', status: 'skipped', decision: 'eligible', client: 1, instance: 1, rule: 1, size: 11.0 * GB, supersededH: 700, seedH: 1500, ratio: 0.9, tracker: 'tracker.public.example', media: [{ title: ep('Lantern Street', 1, 1, 'Wick'), type: 'episode' }, { title: ep('Lantern Street', 1, 2, 'Flame'), type: 'episode' }], reasons: [{ code: 'eligible', message: 'Seed time 62 d >= 14 d' }] },
  { name: 'Salt.Road.2012.1080p.BluRay.x264-GRP', status: 'excluded', decision: 'keep', client: 2, instance: 3, rule: 1, size: 8.9 * GB, supersededH: 900, seedH: 3000, ratio: 5.2, tracker: 'tracker.public.example', media: [{ title: 'Salt Road (2012)', type: 'movie' }], reasons: [{ code: 'excluded_hash', message: 'Hash is on the exclusion list' }] },
  { name: 'Copper.Kettle.2020.1080p.WEB-DL-GRP', status: 'done', decision: 'eligible', client: 1, instance: 3, rule: 1, size: 5.6 * GB, supersededH: 1000, seedH: 1200, ratio: 1.9, tracker: 'tracker.public.example', media: [{ title: 'Copper Kettle (2020)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Seed time 50 d >= 14 d' }], result: 'Removed torrent and data (5.60 GB)' },
  { name: 'Iron.Valley.S02E05.1080p.WEB.h264-GRP', status: 'failed', decision: 'eligible', client: 2, instance: 2, rule: 3, size: 1.6 * GB, supersededH: 400, seedH: 600, ratio: 1.3, tracker: 'anime.example.net', media: [{ title: ep('Iron Valley', 2, 5, 'Slag'), type: 'episode' }], reasons: [{ code: 'eligible', message: 'Seed time 25 d >= 3 d' }], result: 'qBittorrent unreachable: connection refused' },
  { name: 'Moth.Season.2018.1080p.BluRay-GRP', status: 'gone', decision: 'eligible', client: 1, instance: 3, rule: 1, size: 7.7 * GB, supersededH: 1100, seedH: 2000, ratio: 2.0, tracker: 'tracker.public.example', media: [{ title: 'Moth Season (2018)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Seed time 83 d >= 14 d' }], result: 'Torrent no longer in Deluge' },
  { name: 'Dust.and.Copper.S01E01.1080p.WEB.h264-GRP', status: 'not_superseded', decision: 'keep', client: 1, instance: 1, rule: 1, size: 1.9 * GB, supersededH: 260, seedH: 700, ratio: 1.0, tracker: 'tracker.public.example', media: [{ title: ep('Dust and Copper', 1, 1, 'Ore'), type: 'episode' }], reasons: [{ code: 'still_current', message: 'Re-imported; 1 of 1 episodes uses this torrent again' }] },
  { name: 'Riverbend.2018.1080p.BluRay.x264-GRP', status: 'not_superseded', decision: 'keep', client: 1, instance: 3, rule: 1, size: 8.1 * GB, supersededH: 30, seedH: 1100, ratio: 1.6, tracker: 'tracker.public.example', media: [{ title: 'Riverbend (2018)', type: 'movie' }], reasons: [{ code: 'still_in_media_server', message: "Plex 'Plex' still lists Riverbend (2018) (Movies)" }], plexListed: true },
  { name: 'Hollow.Pines.2016.1080p.BluRay-GRP', status: 'kept', decision: 'keep', client: 2, instance: 3, rule: 1, size: 7.2 * GB, supersededH: 800, seedH: 2600, ratio: 3.3, tracker: 'tracker.public.example', media: [{ title: 'Hollow Pines (2016)', type: 'movie' }], reasons: [{ code: 'excluded_label', message: 'Label "keep" is excluded' }] },
]

for (let i = 0; i < 9; i++) {
  seeds.push({
    name: `Weekly.Bulletin.S05E${String(i + 1).padStart(2, '0')}.1080p.WEB.h264-GRP`,
    status: i < 6 ? 'eligible' : 'waiting',
    decision: i < 6 ? 'eligible' : 'waiting',
    client: 1,
    instance: 1,
    rule: 1,
    size: (1.1 + i * 0.13) * GB,
    supersededH: 240 - i * 20,
    seedH: 400 + i * 10,
    ratio: 0.6 + i * 0.1,
    tracker: 'tracker.public.example',
    media: [{ title: ep('Weekly Bulletin', 5, i + 1, `Issue ${i + 1}`), type: 'episode' }],
    reasons: i < 6 ? [{ code: 'eligible', message: 'Seed time >= 14 d' }, { code: 'report_mode', message: 'Report-only mode: no action taken' }] : [{ code: 'grace_not_elapsed', message: 'Grace is 4 d' }],
    eligibleInH: i < 6 ? undefined : 30,
  })
}

// Seed time known and met, ratio short of the rule, grace still running -> no eligible_at.
seeds.push({ name: 'Night.Ferry.2019.1080p.BluRay.x264-HDGRP', status: 'waiting', decision: 'waiting', client: 1, instance: 3, rule: 2, size: 9.6 * GB, supersededH: 5 * 24, seedH: 59 * 24, ratio: 0.75, tracker: 'tracker.private-hd.example', media: [{ title: 'Night Ferry (2019)', type: 'movie' }], reasons: [{ code: 'grace_not_elapsed', message: 'Superseded 5 d ago; grace is 7 d' }, { code: 'ratio_not_met', message: 'Ratio 0.75 < 1.00' }], eligibleInH: null })
// Possible linked copy (SPEC 6.4) and a revoked approval (SPEC 6.6): ids 27 and 28.
// Cross-seeds (SPEC 5.6), ids 29-32: 29+30 one data group (the original waits for its cross-seed), 31 with a removed
// original, 32 not proven (its original is still current).
seeds.push(
  { name: 'Ember.Coast.2020.1080p.BluRay.x264-GRP', status: 'approved', decision: 'eligible', client: 1, instance: 3, rule: 1, size: 12.6 * GB, supersededH: 340, seedH: 1300, ratio: 1.8, tracker: 'tracker.public.example', media: [{ title: 'Ember Coast (2020)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Seed time 54 d >= 14 d' }, { code: 'possible_linked_copy', message: '1 other torrent in this client has the same files in another directory; if it was linked with symlinks, deleting this data would break it' }], linked: true },
  { name: 'Stone.Ferry.2014.720p.BluRay.x264-GRP', status: 'pending_approval', decision: 'eligible', client: 1, instance: 3, rule: 1, size: 4.9 * GB, supersededH: 260, seedH: 1000, ratio: 1.2, tracker: 'tracker.public.example', media: [{ title: 'Stone Ferry (2014)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Seed time 41 d >= 14 d' }, { code: 'not_approved', message: 'Waiting for approval' }], revoked: true },
)
seeds.push(
  { name: 'Quiet.Signal.2022.1080p.BluRay.x264-XSEED', status: 'waiting', decision: 'waiting', client: 1, instance: 3, rule: 2, size: 10.2 * GB, supersededH: 200, seedH: 500, ratio: 1.4, tracker: 'tracker.private-hd.example', media: [{ title: 'Quiet Signal (2022)', type: 'movie' }], reasons: [{ code: 'superseded_cross_seed', message: 'cross-seed of 1 superseded torrent(s): Quiet.Signal.2022.1080p.BluRay.x264-GRP' }, { code: 'seed_time_not_met', message: 'Seed time 20 d 20 h < 30 d' }], eligibleInH: 9 * 24 + 4, parents: [{ name: 'Quiet.Signal.2022.1080p.BluRay.x264-GRP', present: true, superseded: true, id: 30 }], groupWith: 30 },
  { name: 'Quiet.Signal.2022.1080p.BluRay.x264-GRP', status: 'waiting', decision: 'waiting', client: 1, instance: 3, rule: 1, size: 10.2 * GB, supersededH: 200, seedH: 1300, ratio: 2.1, tracker: 'tracker.public.example', media: [{ title: 'Quiet Signal (2022)', type: 'movie' }], reasons: [{ code: 'group_waiting', message: 'waiting for 1 torrent(s) with the same data to meet their own rules, so the data can be deleted together' }], eligibleInH: null, groupWith: 29 },
  { name: 'Long.Shore.S01E02.720p.HDTV.x264-XSEED', status: 'eligible', decision: 'eligible', client: 2, instance: 1, rule: 1, size: 1.2 * GB, supersededH: 600, seedH: 1500, ratio: 0.8, tracker: 'tracker.public.example', media: [{ title: ep('Long Shore', 1, 2, 'Tidewater'), type: 'episode' }], reasons: [{ code: 'superseded_cross_seed', message: 'cross-seed of 1 superseded torrent(s): Long.Shore.S01E02.720p.HDTV.x264-GRP' }, { code: 'eligible', message: "All safety checks of rule 'Default' passed; action: remove_with_data" }], parents: [{ name: 'Long.Shore.S01E02.720p.HDTV.x264-GRP', present: false, superseded: true }] },
  { name: 'Dust.and.Copper.S01E01.1080p.WEB.h264-XSEED', status: 'not_superseded', decision: 'keep', client: 2, instance: 1, rule: 1, size: 1.9 * GB, supersededH: 260, seedH: 700, ratio: 1.0, tracker: 'tracker.public.example', media: [{ title: ep('Dust and Copper', 1, 1, 'Ore'), type: 'episode' }], reasons: [{ code: 'cross_seed_parent_not_superseded', message: 'original Dust.and.Copper.S01E01.1080p.WEB.h264-GRP is not superseded: still_current' }], parents: [{ name: 'Dust.and.Copper.S01E01.1080p.WEB.h264-GRP', present: true, superseded: false, id: 14 }] },
)
seeds.push(
  // ids 33-34: data kept for an unread client (SPEC 6.4b) and for an unusable file list (SPEC 4.4)
  { name: 'Copper.Line.2018.1080p.BluRay.x264-GRP', status: 'eligible', decision: 'eligible', client: 1, instance: 3, rule: 1, size: 8.3 * GB, supersededH: 420, seedH: 1200, ratio: 1.5, tracker: 'tracker.public.example', media: [{ title: 'Copper Line (2018)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Seed time 50 d >= 14 d' }, { code: 'unread_client_data_kept', message: 'data may be used by 1 torrent(s) in Transmission (disabled, last seen Dec 20, 2026); removed without data' }], unread: true },
  { name: 'Pale.Orchard.2015.720p.WEB-DL.DD5.1.H264-GRP', status: 'eligible', decision: 'eligible', client: 2, instance: 3, rule: 1, size: 3.4 * GB, supersededH: 380, seedH: 1100, ratio: 1.2, tracker: 'tracker.public.example', media: [{ title: 'Pale Orchard (2015)', type: 'movie' }], reasons: [{ code: 'eligible', message: 'Seed time 45 d >= 14 d' }, { code: 'file_list_unusable', message: 'file list unusable (file 3 has no name); removed without data' }], noFileList: true },
)

seeds.push(
  // ids 35-37: a vanished cross-seed (SPEC 6.4c), no tracker reported (6.1), a torrent that came back (6.6)
  { name: 'Silver.Birch.2017.1080p.BluRay.x264-GRP', status: 'waiting', decision: 'waiting', client: 1, instance: 3, rule: 1, size: 7.9 * GB, supersededH: 360, seedH: 1400, ratio: 1.7, tracker: 'tracker.public.example', media: [{ title: 'Silver Birch (2017)', type: 'movie' }], reasons: [{ code: 'vanished_sharer', message: "Silver.Birch.2017.1080p.BluRay.x264-XSEED has the same data and left Deluge's list 6 h ago; data is deleted from tomorrow on if it stays away. Your approval was withdrawn; approve again after that" }], eligibleInH: 18, vanished: true },
  { name: 'Old.Mill.Road.2009.720p.BluRay.x264-GRP', status: 'waiting', decision: 'waiting', client: 2, instance: 3, rule: 1, size: 4.1 * GB, supersededH: 310, seedH: 2100, ratio: 2.4, tracker: null, media: [{ title: 'Old Mill Road (2009)', type: 'movie' }], reasons: [{ code: 'no_tracker_host', message: 'The client reports no tracker for this torrent, so no tracker rule can be chosen. It is never removed automatically: remove it by hand in the client, or exclude it.' }], eligibleInH: null },
  { name: 'Winter.Garden.S02E04.1080p.WEB.h264-GRP', status: 'waiting', decision: 'waiting', client: 1, instance: 1, rule: 1, size: 2.4 * GB, supersededH: 460, seedH: 900, ratio: 1.2, tracker: 'tracker.public.example', media: [{ title: ep('Winter Garden', 2, 4, 'Frost'), type: 'episode' }], reasons: [{ code: 'grace_not_elapsed', message: 'Came back 20 h ago; grace is 4 d' }], eligibleInH: 76, reappearedH: 20 },
)
seeds[1].unaccounted = 2 // the Harbor City pack
seeds[1].reasons = [...seeds[1].reasons, { code: 'unaccounted_files', message: '2 video file(s) in this torrent match no recorded import; check them before you approve' }]
seeds[4].note = 'Deluge counts 12 d 12 h of seeding, but the files were completed 18 d ago. A torrent that was paused, or a client that was off, looks the same.'

const inClient = (st: string) => st !== 'gone' && st !== 'done'
const ruleAction = (id: number) => rules.find((r) => r.id === id)!.action
export const torrents: Torrent[] = []

/** Plausible release name of the import that replaced `name`. */
function betterRelease(name: string): string {
  const up = name.replace(/\b(720p|1080p)\b/, (q) => (q === '720p' ? '1080p' : '2160p')).replace(/-[A-Za-z0-9]+$/, '-NEWGRP')
  return up === name ? `${name}.PROPER` : up.replace(/\b(h264|x264)\b/i, 'x265')
}

export const candidates: Candidate[] = seeds.map((s, i) => {
  const id = i + 1
  const h = hash(id)
  let action = ruleAction(s.rule)
  if (s.shares && action === 'remove_with_data') action = 'remove_keep_data'
  // A possible linked copy keeps its data while cross_seeds_use_hardlinks is off (the default).
  const deleteData = action === 'remove_with_data' && !s.linked && !s.unread && !s.noFileList
  const supAt = iso(s.supersededH * H)
  const media: Media[] = s.media.map((m, j) => ({
    instance_id: s.instance,
    media_id: 1000 + id * 20 + j,
    media_type: m.type,
    title: m.title,
    status: s.status === 'not_superseded' && !s.plexListed ? 'current' : 'replaced',
    imported_at: iso((s.supersededH + 300 + j) * H),
    replaced_at: s.status === 'not_superseded' && !s.plexListed ? null : iso((s.supersededH + (s.media.length - 1 - j) * 5) * H),
    replaced_by_download_id: s.status === 'not_superseded' && !s.plexListed ? null : j % 4 === 3 ? null : hash(id * 100 + j),
    replaced_by_title: s.status === 'not_superseded' && !s.plexListed ? null : j % 4 === 3 ? null : betterRelease(s.name),
  }))
  const client = clients.find((c) => c.id === s.client)!
  const rule = rules.find((r) => r.id === s.rule)!
  const decided = ['approved', 'skipped', 'excluded', 'done', 'failed'].includes(s.status)
  const parents = (s.parents ?? []).map((p, j) => {
    const pc = p.id ? clients.find((c) => c.id === seeds[p.id! - 1].client)! : client
    return { client_id: pc.id, client_name: pc.name, hash: p.id ? hash(p.id) : hash(9300 + id * 10 + j), name: p.name, present: p.present, superseded: p.superseded }
  })
  const torrent: Torrent = {
    is_cross_seed: parents.length > 0,
    cross_seed_parents: parents,
    file_list_problem: s.noFileList ? 'file 3 has no name' : null,
    file_sizes_unknown: id === 33 ? 2 : 0,
    tracker_status: [],
    tracker_count: s.tracker ? 1 : 0,
    hash: h,
    name: s.name,
    client_id: s.client,
    client_name: client.name,
    added_at: iso((s.supersededH + 400) * H),
    completed_at: iso((s.supersededH + 399) * H),
    arr_instance_ids: [s.instance],
    candidate_id: id,
    category: s.instance === 3 ? 'radarr' : 'sonarr',
    tags: [],
    content_path: `/downloads/complete/${s.name}`,
    save_path: '/downloads/complete',
    headline_reason: s.reasons[0].code,
    reasons: s.reasons,
    last_seen_at: iso(0.4 * H),
    progress: 1,
    ratio: s.ratio,
    seeding_time_s: s.seedH === null ? null : s.seedH * 3600,
    size_bytes: Math.round(s.size),
    state: 'seeding',
    superseded: s.status !== 'not_superseded',
    superseded_at: s.status === 'not_superseded' ? null : supAt,
    tracker_hosts: s.tracker ? [s.tracker] : [],
  }
  if (inClient(s.status)) torrents.push(torrent)
  return {
    id,
    hash: h,
    name: s.name,
    client_id: s.client,
    client_name: client.name,
    instance_ids: [s.instance],
    status: s.status,
    decision: s.decision,
    rule_id: s.rule,
    rule_name: rule.name,
    planned_action: s.decision === 'keep' ? null : action === 'remove_with_data' && !deleteData ? 'remove_keep_data' : action,
    delete_data: s.decision !== 'keep' && deleteData,
    size_bytes: Math.round(s.size),
    reclaimable_bytes: s.decision !== 'keep' && deleteData ? Math.round(s.size) : 0,
    superseded_at: supAt,
    eligible_at: s.eligibleInH === undefined ? null : s.eligibleInH === null ? null : new Date(now + s.eligibleInH * H).toISOString(),
    tracker_host: s.tracker,
    seeding_time_s: inClient(s.status) && s.seedH !== null ? s.seedH * 3600 : null,
    ratio: inClient(s.status) ? s.ratio : null,
    completed_at: inClient(s.status) ? iso((s.supersededH + 399) * H) : null,
    media_server_checks: s.plexListed
      ? [{ server_id: 1, server_name: 'Plex', listed: true, matches: [
          { item_key: '48213', item_title: s.media[0].title, library: 'Movies', match: 'path', server_path: `/data/media/movies/${s.media[0].title}/${s.media[0].title}.mkv` },
        ] }]
      : s.status === 'not_superseded' || s.decision === 'keep' ? [] : ([{ server_id: 1, server_name: 'Plex', listed: false, matches: [] }] as MediaServerCheck[]),
    shares_data_with: s.shares ? [hash(9000 + id)] : s.groupWith ? [hash(s.groupWith)] : [],
    shares_data_with_other_clients: s.shares ? [{ client_id: 1, client_name: 'Deluge', hash: hash(9100 + id) }] : [],
    possible_linked_copies: s.linked ? [hash(9200 + id)] : [],
    is_cross_seed: parents.length > 0,
    cross_seed_parents: parents,
    data_group: [],
    shares_data_with_unread_clients: s.unread
      ? [
          { client_id: 3, client_name: 'Transmission', hash: hash(9700 + id), name: s.name.replace('-GRP', '-ALT'), reason: 'disabled', last_seen_at: iso(7 * 24 * H) },
          { client_id: -4, client_name: 'Old Deluge', hash: hash(9750 + id), name: s.name, reason: 'removed', last_seen_at: null },
        ]
      : [],
    // As the tracker counts, us included; few for two of them, not known for one.
    seeders: id === 1 ? 2 : id === 33 ? 1 : id === 4 ? null : 6 + ((id * 7) % 60),
    rare: false, // set below
    listing: null,
    auto_removal: null,
    unmet: [], // unmet and approval are filled in by the mock server when it answers
    kind: 'superseded',
    requires_approval: !!s.unaccounted,
    unaccounted_files: s.unaccounted ?? 0,
    summary: '', // filled in by summarize() when the mock server answers
    notes: s.note ? [{ code: 'seeding_clock_reset', message: s.note }] : [],
    shares_data_with_vanished: s.vanished
      ? [{ client_id: 1, client_name: 'Deluge', hash: hash(9800 + id), name: s.name.replace('-GRP', '-XSEED'), last_seen_at: iso(6 * H), hold_until: iso(-18 * H) }]
      : [],
    reappeared_at: s.reappearedH ? iso(s.reappearedH * H) : null,
    removal_confirmed: s.status === 'done' ? true : null,
    unregistered: null,
    reclaimable_uncertain: !!s.linked && s.decision !== 'keep' && deleteData,
    approval_revoked: s.vanished ? { at: iso(0.4 * H), cause: 'vanished_sharer', in_advance: false, message: '', from_action: 'remove_with_data', to_action: null } : s.revoked ? { at: iso(0.4 * H), cause: 'more_destructive', in_advance: false, message: '', from_action: 'remove_keep_data', to_action: 'remove_with_data' } : null,
    action_tag: action === 'tag' ? rule.action_tag : null,
    media,
    reasons: s.reasons,
    decided_at: decided ? iso((s.supersededH - 10) * H) : null,
    decided_by: decided ? (s.status === 'done' || s.status === 'failed' ? 'user:admin' : 'user:admin') : null,
    executed_at: s.status === 'done' || s.status === 'failed' || s.status === 'gone' ? iso((s.supersededH - 20) * H) : null,
    result_message: s.result ?? null,
    created_at: supAt,
    updated_at: iso(0.4 * H),
  }
})

// SPEC 5.6 X9: data groups (CandidateOut.data_group); a member is `waits_for` while the group waits for its own rule.
seeds.forEach((s, i) => {
  if (!s.groupWith) return
  const self = candidates[i]
  const other = candidates[s.groupWith - 1]
  self.data_group = [{
    client_id: other.client_id, client_name: other.client_name, hash: other.hash, name: other.name, candidate_id: other.id, status: other.status, eligible_at: other.eligible_at, present: true,
    waits_for: self.reasons.some((r) => r.code === 'group_waiting') && !other.reasons.some((r) => r.code === 'group_waiting'),
  }]
})

/** SPEC 6.9: few seeders, or an unknown number, where a limit applies and the rule removes. */
export function markRare() {
  for (const c of candidates) {
    if (c.kind !== 'superseded' || c.decision === 'keep') continue
    const own = rules.find((x) => x.id === c.rule_id)?.rare_max_seeders ?? null
    const limit = own ?? (settings.protect_rare ? settings.rare_max_seeders : null)
    c.rare = !!limit && (c.planned_action === 'remove_with_data' || c.planned_action === 'remove_keep_data') && (c.seeders == null || c.seeders <= limit)
    c.reasons = c.reasons.filter((x) => x.code !== 'rare_torrent' && x.code !== 'seeders_unknown')
    if (c.rare) c.reasons.push(c.seeders == null ? { code: 'seeders_unknown', message: 'The client does not know the number of seeders; treated as rare' } : { code: 'rare_torrent', message: `${c.seeders} seeders including you; rare at ${limit} or fewer` })
    c.requires_approval = c.rare || c.unaccounted_files > 0
  }
}
markRare()

// ---------- unregistered torrents (SPEC 5.7), ids 38 and up ----------
const HELD_HOST = 'tracker.small.example' // few torrents there: a deleted one is always held
const BAD_HOST = 'tracker.flaky.example' // has problems now
interface UnregSeed {
  name: string
  title?: string
  host: string | null
  message: string
  sinceH: number
  scans: number
  size: number
  choice: 'delete' | 'keep' | 'keep_required'
  why?: string
  status?: Candidate['status']
  code?: Reason['code']
  codeMsg?: string
  trackers?: Torrent['tracker_status']
  /** the approval was withdrawn because the tracker went bad (U5b) */
  withdrawn?: boolean
  /** SPEC 5.9: answers of the tracker's site, newest first, one per day */
  site?: NonNullable<Candidate['listing']>['checks'][number]['verdict'][]
}
const unregSeeds: UnregSeed[] = [
  { name: 'Marble.Arch.2016.1080p.BluRay.x264-GRP', title: 'Marble Arch (2016)', host: 'tracker.private-hd.example', message: 'Unregistered torrent', sinceH: 290, scans: 291, size: 11.3, site: ['absent', 'absent'], choice: 'delete' },
  { name: 'Lantern.Street.S03E02.1080p.WEB.h264-GRP', title: ep('Lantern Street', 3, 2, 'Ash'), host: 'tracker.private-hd.example', message: 'Trumped: a better release is available', sinceH: 130, scans: 128, size: 2.7, site: ['maybe_listed'], choice: 'delete' },
  { name: 'Garden.Radio.Collection.2011-GRP', host: 'tracker.public.example', message: 'Pruned after 90 days', sinceH: 410, scans: 402, size: 5.2, site: ['absent', 'no_answer', 'absent'], choice: 'keep', why: 'Sonarr/Radarr never grabbed this torrent, so these files may be your only copy.' },
  { name: 'Blue.Heron.2020.2160p.WEB-DL.x265-GRP', title: 'Blue Heron (2020)', host: 'tracker.private-hd.example', message: 'Unregistered torrent', sinceH: 200, scans: 199, size: 21.8, site: ['absent', 'absent'], choice: 'keep_required', why: 'Your library still uses these files (Blue Heron (2020)).' },
  { name: 'Tin.Whistle.S01.720p.HDTV.x264-XSEED', title: ep('Tin Whistle', 1, 1, 'Reed'), host: 'tracker.public.example', message: 'Torrent not registered with this tracker', sinceH: 150, scans: 148, size: 8.4, site: ['absent', 'no_answer'], choice: 'keep_required', why: '1 other torrent uses the same files (Tin.Whistle.S01.720p.HDTV.x264-GRP in Deluge).' },
  { name: 'Coral.Bay.2019.1080p.WEB-DL.H264-GRP', title: 'Coral Bay (2019)', host: 'tracker.public.example', message: 'Unregistered torrent', sinceH: 19, scans: 2, size: 6.1, choice: 'delete', status: 'waiting', code: 'unregistered_not_persistent', codeMsg: 'Seen in 2 of 3 scans, for 19 h of 48 h' },
  { name: 'Amber.Lane.2013.1080p.BluRay.x264-GRP', title: 'Amber Lane (2013)', host: null, message: 'Unregistered torrent', sinceH: 100, scans: 98, size: 9.0, choice: 'delete', status: 'waiting', code: 'unregistered_other_trackers', codeMsg: 'It has 2 trackers and Deluge reports only one of them. The other one may still have it.', trackers: [{ host: null, message: 'Unregistered torrent', state: 'error', tracker_class: 'unregistered' }] },
  { name: 'Paper.Lantern.2014.720p.BluRay.x264-GRP', title: 'Paper Lantern (2014)', host: 'tracker.private-hd.example', message: 'Unregistered torrent', sinceH: 75, scans: 70, size: 4.5, site: ['no_answer'], choice: 'delete', status: 'waiting', code: 'unregistered_not_confirmed', codeMsg: 'Its tracker was not read in this scan. It is checked again in the next one.' },
  ...[1, 2, 3].map((n): UnregSeed => ({ name: `Morning.Ledger.S01E0${n}.1080p.WEB.h264-GRP`, title: ep('Morning Ledger', 1, n, `Page ${n}`), host: HELD_HOST, message: 'Unregistered torrent', sinceH: 60, scans: 58, size: 1.6, choice: 'delete', status: 'waiting', code: 'unregistered_tracker_hold', codeMsg: `3 of 5 torrents of ${HELD_HOST} are unregistered, which looks like a tracker problem` })),
  ...['Hidden.Creek.2011.720p.BluRay.x264-GRP', 'Second.Harvest.2018.1080p.WEB-DL.H264-GRP'].map((name, i): UnregSeed => ({ name, title: i ? 'Second Harvest (2018)' : 'Hidden Creek (2011)', host: BAD_HOST, message: 'Torrent not found', sinceH: 90, scans: 61, size: 5.5 + i, choice: 'delete', status: 'waiting', code: 'unregistered_tracker_unhealthy', codeMsg: `${BAD_HOST} has problems: 14 of 40 torrents report errors and 23 work, so we cannot tell a deleted torrent from a tracker problem`, withdrawn: i === 0 })),
  { name: 'Winter.Palace.2012.1080p.BluRay.x264-GRP', title: 'Winter Palace (2012)', host: 'tracker.private-hd.example', message: 'Torrent not found', sinceH: 96, scans: 94, size: 8.8, site: ['listed', 'absent'], choice: 'keep_required', why: 'Your library still uses these files (Winter Palace (2012)).', status: 'waiting', code: 'unregistered_still_listed', codeMsg: 'Its site still lists it, so tracker and site disagree' },
  { name: 'Stone.Bridge.2010.1080p.BluRay.x264-GRP', title: 'Stone Bridge (2010)', host: 'tracker.public.example', message: 'Unregistered torrent', sinceH: 500, scans: 90, size: 7.0, choice: 'delete', status: 'not_superseded' },
]
const SITE = { 'tracker.private-hd.example': 'Private HD', 'tracker.public.example': 'Public Index' } as Record<string, string>
function siteCheck(verdict: NonNullable<UnregSeed['site']>[number], k: number, u: UnregSeed): NonNullable<Candidate['listing']>['checks'][number] {
  const message = { listed: 'The site lists exactly this torrent.', maybe_listed: 'The site lists a torrent of the same size, without saying which one it is.', absent: `The site lists other releases of ${u.title?.split(' - ')[0] ?? 'this title'}, but not this torrent. A working torrent was found the same way.`, no_answer: 'The answer was cut off, so nothing can be said.' }[verdict]
  return { checked_at: iso((4 + k * 26) * H), verdict, cause: verdict === 'no_answer' ? 'cut_off' : null, indexer_name: SITE[u.host ?? ''] ?? 'Public Index', message }
}
unregSeeds.forEach((u, i) => {
  const id = candidates.length + 1
  const size = Math.round(u.size * GB)
  const del = u.choice === 'delete'
  const status = u.status ?? 'eligible' // the demo starts in report mode; manual and automatic mode turn this into pending_approval
  const base = candidates[0]
  const reasons: Reason[] = [
    { code: 'unregistered', message: `${u.host ?? 'The tracker'} says: ${u.message}` },
    ...(u.code ? [{ code: u.code, message: u.codeMsg! }] : []),
    ...(u.why ? [{ code: 'unregistered_data_kept' as const, message: u.why }] : []),
    ...(status === 'eligible' ? [{ code: 'not_approved' as const, message: 'Waiting for your approval' }] : []),
  ]
  const xseed = u.name.endsWith('-XSEED')
  const c: Candidate = {
    ...base,
    id, hash: hash(id), name: u.name, client_id: 1, client_name: 'Deluge', kind: 'unregistered', requires_approval: true, unaccounted_files: 0,
    approval_revoked: u.withdrawn ? { at: iso(2 * H), cause: 'tracker_hold', in_advance: false, message: '', from_action: 'remove_with_data', to_action: null } : null,
    status, decision: status === 'waiting' ? 'waiting' : status === 'not_superseded' ? 'keep' : 'eligible',
    instance_ids: u.title ? [3] : [], rule_id: null, rule_name: null, tracker_host: u.host, planned_action: del ? 'remove_with_data' : 'remove_keep_data', delete_data: del,
    size_bytes: size, reclaimable_bytes: del ? size : 0, superseded_at: iso(u.sinceH * H), eligible_at: u.code === 'unregistered_not_persistent' ? iso((u.sinceH - 48) * H) : null, reasons,
    unregistered: { tracker_host: u.host, message: u.message, since: iso(u.sinceH * H), scans: u.scans, required_scans: 3, confirmed_from: iso((u.sinceH - 48) * H), data_choice: u.choice, delete_data_chosen: null },
    media: u.title
      ? [{ ...base.media[0], instance_id: 3, media_id: 5000 + i, media_type: / - S\d/.test(u.title) ? 'episode' : 'movie', title: u.title, status: u.choice === 'keep_required' && !xseed ? 'current' : 'replaced', replaced_at: u.choice === 'keep_required' && !xseed ? null : iso((u.sinceH + 90) * H), replaced_by_title: u.choice === 'keep_required' && !xseed ? null : betterRelease(u.name), replaced_by_download_id: null, imported_at: iso((u.sinceH + 900) * H) }]
      : [],
    media_server_checks: base.media_server_checks,
    is_cross_seed: xseed,
    shares_data_with: xseed ? [hash(9900 + id)] : [],
    seeders: null, rare: false,
    listing: u.site ? { checks: u.site.map((v, k) => siteCheck(v, k, u)), contradicts: u.site[0] === 'listed', next_check_at: iso(-(u.site.length > 1 ? 5 * 24 : 20) * H) } : null,
    summary: '', notes: [], created_at: iso(u.sinceH * H),
  }
  candidates.push(c)
  torrents.push({
    ...torrents[0], hash: c.hash, name: c.name, client_id: 1, client_name: 'Deluge', candidate_id: id, size_bytes: size, headline_reason: 'unregistered', reasons, superseded: false, superseded_at: null,
    file_sizes_unknown: 0, tracker_hosts: u.host ? [u.host] : ['tracker.public.example', 'tracker.second.example'], content_path: `/downloads/complete/${c.name}`,
    tracker_status: u.trackers ?? [{ host: u.host, message: u.message, state: 'error', tracker_class: 'unregistered' }], tracker_count: u.host ? 1 : 2,
  })
})

/** [host, working, problems, silent]; the reported ones are counted from the torrents above. */
const reported = (host: string) => unregSeeds.filter((x) => x.host === host && x.status !== 'not_superseded').length
const health = (tracker_host: string, working: number, problems: number, silent: number, over: Partial<TrackerHealth> = {}): TrackerHealth => {
  const unregistered = reported(tracker_host)
  return { tracker_host, torrents: working + problems + silent + unregistered, working, problems, silent, unregistered, healthy: true, hold: null, held: 0, since: null, until: null, can_release: false, released: false, ...over }
}
export const trackers: TrackerHealth[] = [
  health(BAD_HOST, 23, 14, 1, { healthy: false, hold: 'unhealthy', held: reported(BAD_HOST), since: iso(2 * H) }),
  health(HELD_HOST, 2, 0, 0, { hold: 'share', held: reported(HELD_HOST), since: iso(60 * H), can_release: true }),
  health('tracker.private-hd.example', 187, 3, 2),
  health('tracker.public.example', 121, 2, 4),
  health('anime.example.net', 48, 0, 0),
]
export const prowlarr: { current: Prowlarr | null } = {
  current: { url: 'http://127.0.0.1:19696', api_key: MASK, enabled: true, verify_tls: true, timeout_s: 30, searches_per_day: 10, last_ok_at: iso(0.4 * H), last_error: null, created_at: iso(500 * H), updated_at: iso(200 * H) },
}
export const indexers: Indexer[] = [
  { id: 1, name: 'Private HD', enabled: true, healthy: true, problem: null, hosts: ['private-hd.example'], searches_24h: 4 },
  { id: 2, name: 'Public Index', enabled: true, healthy: true, problem: null, hosts: ['public.example'], searches_24h: 3 },
  { id: 3, name: 'Anime Library', enabled: true, healthy: false, problem: 'Prowlarr cannot log in there at the moment', hosts: ['anime.example.net'], searches_24h: 0 },
]
export const pairs: Pair[] = [
  { tracker_host: 'tracker.private-hd.example', torrents: 197, indexer_id: 1, indexer_name: 'Private HD', state: 'proven', cannot_check: false, problem: null, last_checked_at: iso(4 * H) },
  { tracker_host: 'tracker.public.example', torrents: 130, indexer_id: 2, indexer_name: 'Public Index', state: 'confirmed', cannot_check: false, problem: null, last_checked_at: iso(4 * H) },
  { tracker_host: 'anime.example.net', torrents: 48, indexer_id: 3, indexer_name: 'Anime Library', state: 'suggested', cannot_check: false, problem: null, last_checked_at: null },
  { tracker_host: BAD_HOST, torrents: 40, indexer_id: null, indexer_name: null, state: 'none', cannot_check: false, problem: null, last_checked_at: null },
]
export const logging: Logging = {
  local_format: 'text',
  local_level: 'info',
  remote: { enabled: true, protocol: 'gelf_udp', host: 'logs.example.org', port: 12201, tls: false, verify_tls: true, min_level: 'info', include_names: false },
  status: { queued: 0, sent: 1284, dropped: 0, last_sent_at: iso(0.4 * H), last_error: null, last_error_at: null },
}

/** The date on which a hold ends by itself; none while the setting is off. */
export const holdUntil = (h: TrackerHealth): string | null => (h.hold && h.can_release && settings.outage_hold_expires && h.since ? new Date(Date.parse(h.since) + settings.outage_hold_days * 24 * H).toISOString() : null)
export const trackerHolds = (): TrackerHold[] =>
  trackers.filter((h) => h.hold).map((h) => ({ tracker_host: h.tracker_host, kind: h.hold!, held: h.held, unregistered: h.unregistered, total: h.torrents, since: h.since!, until: holdUntil(h), can_release: h.can_release, released: h.released }))

const msg = (message: string, tracker_host: string | null, torrents: number, cls: TrackerMessage['tracker_class'], mark_id: number | null = null, builtin = cls): TrackerMessage => ({
  torrents_all_trackers: torrents, message, message_key: message.toLowerCase().replace(/\d+/g, '#'), tracker_host, torrents, tracker_class: cls, builtin_class: builtin, mark_id, can_mark_removed: builtin !== 'tracker_problem',
})
export const trackerMessages: TrackerMessage[] = [
  msg('Other: repacked with more subtitles', 'tracker.private-hd.example', 14, 'unknown_error'),
  msg('Replaced by season pack', 'tracker.private-hd.example', 23, 'unknown_error'),
  msg('Replaced by season pack', 'tracker.public.example', 5, 'unknown_error'),
  msg('Please read the news page', 'anime.example.net', 6, 'blank', 2, 'unknown_error'),
  // One row per message and tracker, counted from the unregistered torrents above.
  ...[...new Map(unregSeeds.filter((x) => x.status !== 'not_superseded').map((x) => [`${x.message}|${x.host}`, x])).values()].map((x) => {
    const n = unregSeeds.filter((y) => y.status !== 'not_superseded' && y.message === x.message && y.host === x.host).length
    return x.message === 'Pruned after 90 days' ? msg(x.message, x.host, n, 'unregistered', 1, 'unknown_error') : msg(x.message, x.host, n, 'unregistered')
  }),
  msg('Connection timed out', 'tracker.public.example', 17, 'tracker_problem'),
]
for (const m of trackerMessages) m.torrents_all_trackers = trackerMessages.filter((x) => x.message_key === m.message_key).reduce((n, x) => n + x.torrents, 0)
export const messageMarks: MessageMark[] = [
  { id: 1, message: 'Pruned after 90 days', message_key: 'pruned after # days', tracker_host: null, meaning: 'removed', created_at: iso(200 * H) },
  { id: 2, message: 'Please read the news page', message_key: 'please read the news page', tracker_host: 'anime.example.net', meaning: 'ignore', created_at: iso(90 * H) },
]

const day = (t: string) => new Date(t).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
/** Stand-in for the server's services/summary.py (SPEC 8.9): same shape, only for the demo data. */
export function summarize(c: Candidate): string {
  const has = (code: Reason['code']) => c.reasons.some((x) => x.code === code)
  const files = `${c.delete_data ? 'its files are deleted too' : 'its files are kept'}${c.unaccounted_files ? `, but ${c.unaccounted_files} video files in it were never imported` : ''}`
  const next =
    c.status === 'pending_approval' || c.status === 'failed' ? `waits for your approval, ${files}`
    : c.status === 'approved' && c.advance_approval ? `ready and approved in advance; the next daily check removes it, ${files}`
    : c.status === 'approved' ? `approved, runs next; ${files}`
    : c.status === 'eligible' ? 'ready, but report-only mode changes nothing'
    : c.status === 'done' ? 'removed'
    : c.status === 'gone' ? 'it is no longer in the client'
    : c.status === 'skipped' ? 'you skipped it'
    : c.status === 'excluded' ? 'you excluded it'
    : has('no_tracker_host') ? 'the client reports no tracker, so it is never removed automatically'
    : has('vanished_sharer') ? `waits until ${day(c.shares_data_with_vanished[0].hold_until)} because a torrent with the same files disappeared; your approval was withdrawn`
    : c.advance_approval ? `you approved it in advance; the daily check removes it once it is ready, ${files}`
    : has('unregistered_still_listed') ? "waits, because the tracker's own site still lists it"
    : has('unregistered_tracker_unhealthy') ? `waits, because the tracker has problems${c.approval_revoked ? '; your approval was withdrawn' : ''}`
    : has('unregistered_tracker_hold') ? 'waits, because a deleted torrent cannot be told from a tracker problem yet'
    : has('unregistered_other_trackers') ? 'waits, because another tracker may still have it'
    : has('unregistered_not_confirmed') ? 'waits for the next scan to check the tracker again'
    : has('group_waiting') ? 'waits for a torrent with the same files'
    : c.eligible_at ? `waits until ${day(c.eligible_at)}`
    : 'waits for its tracker rule'
  if (c.unregistered) {
    if (c.status === 'not_superseded') return `${c.unregistered.tracker_host} lists this torrent again; nothing is done.`
    return `${c.unregistered.tracker_host ?? 'A tracker'} says '${c.unregistered.message}' since ${day(c.unregistered.since)} (${c.unregistered.scans} scans); ${next}.`
  }
  if (c.status === 'not_superseded' || c.status === 'kept') return `Kept: ${c.reasons[0].message}.`
  const by = c.media.find((m) => m.replaced_by_title)?.replaced_by_title
  return `Replaced on ${day(c.superseded_at)}${by ? ` by ${by.replace(/-[A-Za-z0-9]+$/, '')}` : ''}; ${next}.`
}

// A cross-seed and a couple of ordinary torrents for the torrents list.
torrents.push({
  ...torrents[2],
  hash: hash(9003),
  name: torrents[2].name,
  candidate_id: null,
  arr_instance_ids: [],
  category: 'cross-seed',
  headline_reason: 'not_grabbed_by_arr',
  reasons: [{ code: 'not_grabbed_by_arr', message: 'No Sonarr/Radarr grab matches this hash' }],
  superseded: false,
  superseded_at: null,
})

// Torrents Sonarr/Radarr call replaced but Plex still lists: no candidate row (SPEC 5.5), visible via
// GET /torrents?reason=still_in_media_server and counted in kept_by_media_server.
for (const [i, name, title] of [
  [1, 'Signal.Harbor.2003.1080p.BluRay.x264-GRP', 'Signal Harbor (2003)'],
  [2, 'Tidal.Ballad.S01.1080p.WEB-DL.DDP5.1.H.264-GRP', 'Tidal Ballad - S01E01'],
  [3, 'Signal.Harbor.2003.1080p.BluRay.x264-XSEED', 'Signal Harbor (2003)'],
] as const) {
  const msg = `Plex 'Plex' still lists ${title} (${i === 2 ? 'TV Shows' : 'Movies'})`
  torrents.push({
    ...torrents[0],
    hash: hash(9500 + i),
    name,
    candidate_id: null,
    category: i === 1 ? 'radarr' : i === 3 ? 'cross-seed' : 'sonarr',
    size_bytes: Math.round((i === 2 ? 31.2 : 9.4) * GB),
    // SPEC 5.6: a cross-seed of Signal Harbor; kept like its original while Plex lists the files
    is_cross_seed: i === 3,
    cross_seed_parents: i === 3 ? [{ client_id: 1, client_name: 'Deluge', hash: hash(9501), name: 'Signal.Harbor.2003.1080p.BluRay.x264-GRP', present: true, superseded: false }] : [],
    arr_instance_ids: i === 3 ? [] : torrents[0].arr_instance_ids,
    file_list_problem: i === 2 ? 'the file list is not a list' : null,
    file_sizes_unknown: i === 1 ? 1 : 0,
    headline_reason: 'still_in_media_server',
    reasons: [{ code: 'still_in_media_server', message: msg }],
    superseded: false,
    superseded_at: null,
    content_path: `/downloads/complete/${name}`,
  })
}

// source_kind values as the runner sends them: arr | client | media_server
const PARTIAL_FAILURES: Run['failures'] = [
  { source_kind: 'media_server', source_id: 1, name: 'Plex', error: 'connection refused (127.0.0.1:32400)' },
  { source_kind: 'client', source_id: 2, name: 'qBittorrent', error: 'file list fetch failed: timed out after 60 s' },
  { source_kind: 'arr', source_id: 2, name: 'Sonarr Anime', error: 'Authentication failed (HTTP 401)' },
]

// SPEC 5.6 X10/X11: groups of torrents with the same data, executed together (run i=2) and as a dry run (i=5).
type RunGroups = Run['stats']['groups']
const member = (name: string, result: RunGroups[number]['members'][number]['result'], n: number, error: string | null = null) => ({ client_id: 1, hash: hash(9600 + n), name, action: 'remove_with_data' as const, delete_data: true, result, error })
export const GROUP_OK = 'g-7f3a91c2e4'
export const GROUP_ABORTED = 'g-2b8d04e6f1'
const RUN_GROUPS: Record<number, RunGroups> = {
  2: [
    { group: GROUP_OK, result: 'ok', cause: null, members: [member('Glass.Tide.2019.1080p.BluRay.x264-XSEED', 'ok', 1), member('Glass.Tide.2019.1080p.BluRay.x264-GRP', 'ok', 2)] },
    {
      group: GROUP_ABORTED,
      result: 'aborted',
      cause: 'Amber.Road.S02E03.1080p.WEB.h264-XSEED failed: torrent is locked by another operation',
      members: [member('Amber.Road.S02E03.1080p.WEB.h264-XSEED', 'failed', 3, 'torrent is locked by another operation'), member('Amber.Road.S02E03.1080p.WEB.h264-GRP', 'aborted', 4)],
    },
  ],
  5: [{ group: 'g-55c0e19ad3', result: 'dry_run', cause: null, members: [member('Quiet.Signal.2022.1080p.BluRay.x264-XSEED', 'dry_run', 5), member('Quiet.Signal.2022.1080p.BluRay.x264-GRP', 'dry_run', 6)] }],
}

export const runs: Run[] = Array.from({ length: 30 }, (_, i) => {
  const id = 120 - i
  const started = (0.4 + i * 3) * H
  const partialAt = [0, 3, 16].indexOf(i)
  const status: Run['status'] = partialAt >= 0 ? 'partial' : i === 9 ? 'failed' : 'succeeded'
  return {
    id,
    trigger: i % 7 === 0 || [3, 5, 16].includes(i) ? 'manual' : i % 8 === 2 ? 'daily_check' : 'recheck',
    mode: 'report',
    dry_run: i === 5,
    status,
    started_at: iso(started),
    finished_at: iso(started - 42_000),
    error: status === 'failed' ? 'Database is locked' : null,
    failures: status === 'partial' ? [PARTIAL_FAILURES[partialAt]] : [],
    stats: partialAt >= 0 ? { torrents_seen: 412, arr_grabbed: 377, superseded: 0, eligible: 0, waiting: 0, actions_planned: 0, actions_ok: 0, actions_failed: 0, actions_dry_run: 0, bytes_reclaimable: 0, bytes_freed: 0, evaluated: false, kept_by_media_server: 0, waiting_for_indexing: 0, groups: [], groups_aborted: 0, cross_seeds: 0, actions_aborted: 0, unregistered: 0, tracker_holds: [], removals_unconfirmed: 0, removed_in_advance: 0, forced: 0, approvals_withdrawn: 0, listing_checks: 0, listing_no_answer: 0, prowlarr_error: null, would_remove: 0 } : { torrents_seen: 412, arr_grabbed: 377, superseded: 24, eligible: 10, waiting: 9, ...((RUN_GROUPS[i] ?? []).some((g) => g.result === 'aborted') ? { actions_planned: 4, actions_ok: 1, actions_failed: 1, actions_aborted: 2 } : { actions_planned: 0, actions_ok: 0, actions_failed: 0, actions_aborted: 0 }), actions_dry_run: i === 5 ? 10 : 0, bytes_reclaimable: 0, bytes_freed: 0, evaluated: true, kept_by_media_server: 4, waiting_for_indexing: 7, cross_seeds: 4, unregistered: 13, tracker_holds: trackerHolds(), removals_unconfirmed: 0, removed_in_advance: 0, forced: 0, approvals_withdrawn: 0, listing_checks: 0, listing_no_answer: 0, prowlarr_error: null, would_remove: 0, groups: RUN_GROUPS[i] ?? [], groups_aborted: (RUN_GROUPS[i] ?? []).filter((g) => g.result === 'aborted').length },
  }
})

export const audit: Audit[] = []
let auditId = 1
export function pushAudit(a: Omit<Audit, 'id'>) {
  audit.unshift({ ...a, id: auditId++ })
}
{
  const base = { action: null, bytes_freed: null, client_id: null, client_name: null, details: {}, dry_run: false, hash: null, reasons: [], result: null, rule_id: null, rule_name: null, size_bytes: null, torrent_name: null }
  const list: Omit<Audit, 'id'>[] = []
  for (const r of [...runs].reverse()) {
    list.push({ ...base, ts: r.started_at, run_id: r.id, actor: r.trigger === 'manual' ? 'user:admin' : 'scheduler', event: 'run_started', message: `${r.trigger === 'manual' ? 'Manual' : r.trigger === 'recheck' ? 'Recheck' : 'daily_check'} run started (${r.mode}${r.dry_run ? ', dry run' : ''})` })
    if (r.dry_run) {
      for (const c of candidates.filter((c) => c.status === 'eligible').slice(0, 4))
        list.push({ ...base, ts: r.started_at, run_id: r.id, actor: 'system', event: 'action', dry_run: true, result: 'dry_run', action: c.planned_action, client_id: c.client_id, client_name: c.client_name, hash: c.hash, torrent_name: c.name, rule_id: c.rule_id, rule_name: c.rule_name, size_bytes: c.size_bytes, bytes_freed: 0, reasons: c.reasons, message: 'Dry run: would remove torrent and data' })
    }
    list.push({ ...base, ts: r.finished_at!, run_id: r.id, actor: 'system', event: 'run_finished', result: r.status, message: r.status === 'failed' ? `Run failed: ${r.error}` : r.status === 'partial' ? 'Run finished with source failures; no actions executed' : `Run finished: ${r.stats.superseded} superseded, ${r.stats.eligible} eligible` })
  }
  for (const c of candidates.filter((c) => c.executed_at)) {
    list.push({ ...base, ts: c.executed_at!, run_id: 100, actor: 'user:admin', event: 'action', result: c.status === 'done' ? 'ok' : c.status === 'failed' ? 'failed' : 'gone', action: c.planned_action, client_id: c.client_id, client_name: c.client_name, hash: c.hash, torrent_name: c.name, rule_id: c.rule_id, rule_name: c.rule_name, size_bytes: c.size_bytes, bytes_freed: c.status === 'done' ? c.size_bytes : 0, reasons: c.reasons, message: c.result_message ?? '' })
  }
  for (const c of candidates.filter((c) => c.decided_at)) {
    const verb = c.status === 'skipped' ? 'skip' : c.status === 'excluded' ? 'exclude' : 'approve'
    list.push({ ...base, ts: c.decided_at!, run_id: null, actor: 'user:admin', event: 'user_decision', result: 'ok', action: c.planned_action, client_id: c.client_id, client_name: c.client_name, hash: c.hash, torrent_name: c.name, size_bytes: c.size_bytes, message: `${verb}: ${c.name}`, details: { verb } })
  }
  // Stone Ferry: approved while a cross-seed shared the data (kept); the cross-seed was removed, the next run revoked it (SPEC 6.6).
  for (const c of candidates.filter((c) => c.name.startsWith('Stone.Ferry'))) {
    list.push({ ...base, ts: iso(30 * H), run_id: null, actor: 'user:admin', event: 'user_decision', result: 'ok', action: 'remove_keep_data', client_id: c.client_id, client_name: c.client_name, hash: c.hash, torrent_name: c.name, size_bytes: c.size_bytes, message: `approve: ${c.name} (pending_approval -> approved)`, details: { verb: 'approve', from: 'pending_approval', to: 'approved' } })
    list.push({ ...base, ts: iso(0.4 * H), run_id: runs[0]?.id ?? null, actor: 'system', event: 'candidate_status', result: 'ok', client_id: c.client_id, client_name: c.client_name, hash: c.hash, torrent_name: c.name, size_bytes: c.size_bytes, message: `${c.name}: approved -> pending_approval (approval revoked: the action is now remove with data, more destructive than approved)` })
  }
  // Run #118 (i=2): one group done, one stopped because its cross-seed failed (SPEC 5.6 X11).
  {
    const r = runs[2]
    const ts = r.finished_at!
    for (const g of r.stats.groups) {
      for (const m of g.members)
        list.push({ ...base, ts, run_id: r.id, actor: 'system', event: 'action', result: m.result, action: m.action, client_id: m.client_id, client_name: 'Deluge', hash: m.hash, torrent_name: m.name, size_bytes: 3 * GB, bytes_freed: m.result === 'ok' ? 3 * GB : 0, group: g.group, details: { delete_data: true, group: g.group }, message: m.result === 'ok' ? `did remove with data: ${m.name}` : m.result === 'failed' ? `failed: remove with data: ${m.name} (${m.error})` : `aborted: ${m.name} (group stopped)` })
      if (g.result === 'aborted') {
        const cause = g.members.find((m) => m.result === 'failed')!
        list.push({ ...base, ts, run_id: r.id, actor: 'system', event: 'group_aborted', result: 'aborted', client_id: cause.client_id, client_name: 'Deluge', hash: cause.hash, torrent_name: cause.name, group: g.group, message: `group stopped: ${cause.name} failed; ${g.members.length - 1} other torrent(s) not attempted`, details: { group: g.group, cause: { client_id: cause.client_id, hash: cause.hash, name: cause.name, result: cause.result, error: cause.error }, members: g.members } })
      }
    }
  }
  list.push({ ...base, ts: iso(48 * H), run_id: null, actor: 'user:admin', event: 'config_changed', result: 'ok', message: 'Rule "Private HD tracker" changed: grace_hours, min_seed_time_hours', details: { fields: ['grace_hours', 'min_seed_time_hours'] } })
  list.push({ ...base, ts: iso(30 * H), run_id: null, actor: 'user:admin', event: 'config_changed', result: 'ok', message: 'Instance "Sonarr Anime" changed: api_key', details: { fields: ['api_key'] } })
  list.push({ ...base, ts: iso(72 * H), run_id: null, actor: 'user:admin', event: 'auth', result: 'ok', message: 'Login from 127.0.0.1' })
  list.sort((a, b) => a.ts.localeCompare(b.ts))
  list.forEach(pushAudit)
}

/** SPEC 5.10: what became of the torrents that would have been removed. `?mock_wrong=1` adds one that works again. */
export function wouldRemoveHistory(): WouldRemove[] {
  const D = 86_400_000
  const row = (id: number, name: string, tracker_host: string, first: number, outcome: WouldRemove['outcome'], at: number, message: string): WouldRemove => ({
    id, name, tracker_host, outcome, message, client_name: 'Deluge', hash: String(id).padStart(40, 'a'), size_bytes: (4 + id * 1.7) * 1024 ** 3, tracker_message: 'Unregistered torrent', reported_since: iso((first + 3) * D), first_at: iso(first * D), outcome_at: iso(at * D),
    candidate_id: candidates.find((c) => c.name === name)?.id ?? null,
    evidence: [first, first + 1].map((d) => ({ at: iso(d * D), indexer: tracker_host.includes('public') ? 'Public Index' : 'Private HD', results: 6, same_title: 2 })),
  })
  const gone = 'The tracker still says it is gone.'
  return [
    ...(new URLSearchParams(location.search).get('mock_wrong') ? [row(6, 'Silent.Quarry.2014.1080p.BluRay.x264-GRP', 'tracker.private-hd.example', 12, 'working_again', 5, 'It works again. Removing it would have been wrong.')] : []),
    row(5, 'Glass.Orchard.2015.1080p.BluRay.x264-GRP', 'tracker.public.example', 9, 'listed_again', 2, "The tracker's site lists it again. Removing it may have been wrong."),
    row(4, 'Garden.Radio.Collection.2011-GRP', 'tracker.public.example', 0.2, 'still_deleted', 0.2, gone),
    row(3, 'Blue.Heron.2020.2160p.WEB-DL.x265-GRP', 'tracker.private-hd.example', 0.2, 'still_deleted', 0.2, gone),
    row(2, 'Paper.Harbor.2012.720p.BluRay.x264-GRP', 'tracker.private-hd.example', 16, 'removed', 11, 'It was removed since.'),
    row(1, 'Long.Winter.S02.1080p.WEB.h264-GRP', 'tracker.public.example', 20, 'left_client', 14, 'It left the client without ArrJanitor.'),
  ]
}
