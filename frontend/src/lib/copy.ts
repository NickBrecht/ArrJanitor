/** Copies text. The clipboard API exists only on https and localhost; a home server is mostly opened over plain http, where
 * the old way still works. Resolves to false when neither did. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // refused: try the old way
  }
  const before = document.activeElement as HTMLElement | null
  const t = document.createElement('textarea')
  t.value = text
  t.readOnly = true
  t.style.cssText = 'position:fixed;top:0;opacity:0'
  // Inside an open modal dialog everything outside it is inert.
  const dialogs = document.querySelectorAll('dialog[open]')
  ;(dialogs[dialogs.length - 1] ?? document.body).append(t)
  t.select()
  try {
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    t.remove()
    before?.focus()
  }
}
