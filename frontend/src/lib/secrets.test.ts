import { describe, expect, it } from 'vitest'
import { MASK } from '../api/types'
import { buildPatch, needsSecretAgain, secretInputValue } from './secrets'

describe('secretInputValue', () => {
  it('turns an emptied box of a saved secret into MASK (unchanged)', () => {
    expect(secretInputValue('', true)).toBe(MASK)
  })
  it('keeps an empty box empty when nothing was saved', () => {
    expect(secretInputValue('', false)).toBe('')
  })
  it('passes typed values through', () => {
    expect(secretInputValue('abc', true)).toBe('abc')
  })
})

describe('buildPatch', () => {
  const saved = { name: 'Sonarr', url: 'http://sonarr:8989', api_key: MASK, enabled: true, path_mappings: [{ server_prefix: '/a', arr_prefix: '/b' }] }

  it('omits an unchanged (masked) secret and unchanged fields', () => {
    expect(buildPatch(saved, { ...saved }, 'api_key', true)).toEqual({})
  })
  it('sends only changed fields', () => {
    expect(buildPatch(saved, { ...saved, name: 'Sonarr 4K' }, 'api_key', true)).toEqual({ name: 'Sonarr 4K' })
  })
  it('sends a newly typed secret', () => {
    expect(buildPatch(saved, { ...saved, api_key: 'newkey' }, 'api_key', true)).toEqual({ api_key: 'newkey' })
  })
  it('clears a saved optional secret with an empty string', () => {
    expect(buildPatch({ ...saved, password: MASK }, { ...saved, password: null }, 'password', true)).toEqual({ password: '' })
  })
  it('never sends a clear for a secret that was not saved', () => {
    expect(buildPatch({ ...saved, password: null }, { ...saved, password: null }, 'password', false)).toEqual({})
  })
  it('compares arrays by value', () => {
    expect(buildPatch(saved, { ...saved, path_mappings: [{ server_prefix: '/a', arr_prefix: '/b' }] }, 'token', true)).toEqual({})
    expect(buildPatch(saved, { ...saved, path_mappings: [] }, 'token', true)).toEqual({ path_mappings: [] })
  })
  it('never sends kind', () => {
    expect(buildPatch(saved, { ...saved, kind: 'radarr' }, 'api_key', true)).toEqual({})
  })
})

describe('needsSecretAgain', () => {
  it('is true when the origin changes and the saved secret was not re-entered', () => {
    expect(needsSecretAgain('http://sonarr:8989', 'http://evil:8989', MASK, true)).toBe(true)
    expect(needsSecretAgain('http://sonarr:8989', 'https://sonarr:8989', MASK, true)).toBe(true)
  })
  it('is false for a path-only change or when a new secret is typed', () => {
    expect(needsSecretAgain('http://sonarr:8989', 'http://SONARR:8989/base', MASK, true)).toBe(false)
    expect(needsSecretAgain('http://sonarr:8989', 'http://evil:8989', 'typed', true)).toBe(false)
  })
})
