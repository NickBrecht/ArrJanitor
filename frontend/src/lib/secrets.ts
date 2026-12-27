// Secret-field and PATCH rules (SPEC 8.4). Pure functions so they can be unit-tested.
import { MASK } from '../api/types'

/**
 * Value to store when the user edits a secret input. Clearing the box of a saved secret means
 * "keep the saved one" (MASK), never "send an empty string".
 */
export function secretInputValue(raw: string, isSet: boolean): string {
  return raw === '' && isSet ? MASK : raw
}

/**
 * Builds a PATCH body: only fields that differ from the saved object. The secret is omitted while it is
 * MASK (unchanged); `null` for a saved optional secret becomes "" (clear); a new value is sent as typed.
 */
export function buildPatch(original: Record<string, unknown>, next: Record<string, unknown>, secretKey: string, secretSaved: boolean, skip: string[] = ['kind']): Record<string, unknown> {
  const patch: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(next)) {
    if (skip.includes(k)) continue
    if (k === secretKey) {
      if (v === MASK || v === undefined) continue
      if (v === null || v === '') {
        if (secretSaved) patch[k] = ''
        continue
      }
      patch[k] = v
    } else if (JSON.stringify(original[k] ?? null) !== JSON.stringify(v ?? null)) patch[k] = v
  }
  return patch
}

/** scheme://host:port of a URL, lowercased; the input itself when it does not parse. */
export function originOf(url: string): string {
  try {
    return new URL(url.trim()).origin.toLowerCase()
  } catch {
    return url
  }
}

/** True when the server would answer 422 secret_required: origin changed but the saved secret was not re-entered. */
export function needsSecretAgain(savedUrl: string, newUrl: string, secret: string, secretSaved: boolean): boolean {
  return secretSaved && secret === MASK && originOf(newUrl) !== originOf(savedUrl)
}
