import { describe, expect, it } from 'vitest'
import { formatBytes, formatHours } from './format'

describe('formatBytes (binary, IEC labels, like Sonarr/Radarr)', () => {
  it.each([
    [0, '0 B'],
    [512, '512 B'],
    [1024, '1 KiB'],
    [1536, '1.5 KiB'],
    [1610612736, '1.5 GiB'],
    [4 * 1024 ** 3, '4 GiB'],
    [4_000_000_000, '3.7 GiB'],
    [184 * 1024 ** 3, '184 GiB'],
    [1024 ** 4 * 2.25, '2.3 TiB'],
    [1024 * 1024 - 1, '1 MiB'],
    [-2048, '-2 KiB'],
  ])('%d -> %s', (n, want) => expect(formatBytes(n)).toBe(want))
  it('shows a dash for missing values', () => {
    expect(formatBytes(null)).toBe('-')
    expect(formatBytes(undefined)).toBe('-')
  })
})

describe('formatHours', () => {
  it.each([
    [0.5, '30 min'],
    [0.999, '1 h'],
    [5, '5 h'],
    [23.6, '1 d'],
    [24 * 45 + 23.7, '46 d'],
    [24 * 194 + 23.5, '195 d'],
    [24 * 4 + 6, '4 d 6 h'],
    [336, '14 d'],
  ])('%d h -> %s', (n, want) => expect(formatHours(n)).toBe(want))
})
