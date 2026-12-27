import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'

/** Minimal render helper (no testing-library): mounts into a fresh div and returns it. */
export async function render(ui: ReactNode): Promise<{ container: HTMLElement; root: Root; unmount: () => Promise<void> }> {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const root = createRoot(container)
  await act(async () => root.render(ui))
  return {
    container,
    root,
    unmount: async () => {
      await act(async () => root.unmount())
      container.remove()
    },
  }
}

export async function click(el: Element | null) {
  if (!el) throw new Error('element not found')
  await act(async () => (el as HTMLElement).click())
}

/** Sets an input's value the way a user would, so React's onChange fires. */
export async function type(el: Element | null, value: string) {
  if (!el) throw new Error('element not found')
  const input = el as HTMLInputElement
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
  await act(async () => {
    setter.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
}
