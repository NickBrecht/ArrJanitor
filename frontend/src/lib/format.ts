// Display formatting. API datetimes are UTC ISO-8601; the UI shows browser local time (SPEC 1).

/**
 * Binary sizes with IEC labels and one decimal, exactly like Sonarr/Radarr (filesize `{ base: 2, round: 1 }`,
 * which yields KiB/MiB/GiB), Deluge and qBittorrent, so numbers agree side by side: 1610612736 -> "1.5 GiB".
 */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return '-'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  const neg = bytes < 0
  let v = Math.abs(bytes)
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  let text = i === 0 ? String(Math.round(v)) : (Math.round(v * 10) / 10).toString()
  // 1023.96 KiB rounds to "1024 KiB": carry into the next unit like filesize does.
  if (Number(text) >= 1024 && i < units.length - 1) {
    i++
    text = '1'
  }
  return `${neg ? '-' : ''}${text} ${units[i]}`
}

const dateFmt = new Intl.DateTimeFormat(undefined, {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
})

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '-'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : dateFmt.format(d)
}

const dayTimeFmt = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
/** Day and time without the year, for dates that are near: "30 Dec, 04:00". */
export function formatDayTime(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : dayTimeFmt.format(d)
}

/** "3 h ago", "in 12 min". */
export function formatRelative(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return '-'
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return iso
  const diff = t - now
  const abs = Math.abs(diff)
  const min = 60_000
  const hour = 60 * min
  const day = 24 * hour
  let text: string
  if (abs < min) return diff >= 0 ? 'in under a minute' : 'just now'
  else if (abs < hour) text = `${Math.round(abs / min)} min`
  else if (abs < 2 * day) text = `${Math.round(abs / hour)} h`
  else text = `${Math.round(abs / day)} d`
  return diff >= 0 ? `in ${text}` : `${text} ago`
}

/** Hours (API unit) as "14 d", "4 d 6 h", "90 min". */
/** Hours (API unit) as "14 d", "4 d 6 h", "90 min". The total is rounded first, so never "45 d 24 h". */
export function formatHours(hours: number | null | undefined): string {
  if (hours === null || hours === undefined || Number.isNaN(hours)) return '-'
  if (hours < 1) {
    const m = Math.round(hours * 60)
    return m === 60 ? '1 h' : `${m} min`
  }
  const total = Math.round(hours)
  const d = Math.floor(total / 24)
  const h = total % 24
  if (d === 0) return `${h} h`
  return h ? `${d} d ${h} h` : `${d} d`
}

export function formatSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '-'
  return formatHours(seconds / 3600)
}

export function formatRatio(r: number | null | undefined): string {
  if (r === null || r === undefined) return '-'
  return r.toFixed(2)
}

export function shortHash(h: string | null | undefined): string {
  if (!h) return '-'
  return h.length > 12 ? `${h.slice(0, 8)}…` : h
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

/** Integer with thousands separators in the browser's locale. */
export function formatCount(n: number): string {
  return n.toLocaleString()
}

/** Texts from other programs come with or without a full stop. */
export const endSentence = (s: string) => s.trim().replace(/[.:;,]?$/, '.')
