// Wording of the two schedules (SPEC 7.1).
import type { RunTrigger } from '../api/types'
import { plural } from './format'

export const RECHECK_HELP = 'Looks at the torrents ArrJanitor already knows: how long they have seeded, and what their tracker says. It asks only your download clients, and Prowlarr if you set it up. It never removes anything.'
export const LATER_HELP = 'The longer the time between full scans, the later a replaced torrent is found.'
export const FULL_SCAN_HELP = 'Reads everything, Sonarr, Radarr and Plex too, and finds torrents that were replaced. Of the two, only the full scan can remove anything.'

export const intervalText = (minutes: number): string => {
  if (minutes % 1440 === 0 && minutes > 1440) return plural(minutes / 1440, 'day')
  return minutes % 60 === 0 ? (minutes === 60 ? 'hour' : `${minutes / 60} hours`) : minutes % 30 === 0 && minutes > 60 ? `${minutes / 60} hours` : `${minutes} minutes`
}

/** What a run looked at, as the first word in Activity; the trigger says why it ran. */
export const RUN_KIND: Record<RunTrigger, string> = { scheduled: 'Full scan', manual: 'Full scan', daily_check: 'Full scan', recheck: 'Check of the list', apply: 'Removal', force: 'Removal' }
