import { act, useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MASK } from '../api/types'
import { useFeedback } from '../lib/ctx'
import { click, render, type } from '../test/render'
import { FeedbackProvider } from './feedback'
import { SecretField } from './fields'

afterEach(() => {
  document.body.innerHTML = ''
})

describe('confirmation dialog with acknowledgement', () => {
  it('keeps the confirm button disabled until the box is ticked', async () => {
    let result: boolean | undefined
    function Trigger() {
      const { confirm } = useFeedback()
      return (
        <button
          type="button"
          id="go"
          onClick={() => void confirm({ title: 'Approve?', body: 'x', confirmLabel: 'Approve and delete 1 GiB', danger: true, acknowledge: 'I understand' }).then((r) => (result = r))}
        >
          go
        </button>
      )
    }
    const { unmount } = await render(
      <FeedbackProvider>
        <Trigger />
      </FeedbackProvider>,
    )
    await click(document.getElementById('go'))
    const submit = document.querySelector<HTMLButtonElement>('dialog button[type=submit]')!
    expect(submit.textContent).toContain('Approve and delete 1 GiB')
    expect(submit.disabled).toBe(true)

    // Submitting the form while unacknowledged must not resolve.
    await act(async () => document.querySelector('dialog form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
    expect(result).toBeUndefined()

    await click(document.querySelector('dialog input[type=checkbox]'))
    expect(submit.disabled).toBe(false)
    await click(submit)
    expect(result).toBe(true)
    await unmount()
  })

  it('resolves false on cancel', async () => {
    let result: boolean | undefined
    function Trigger() {
      const { confirm } = useFeedback()
      return <button type="button" id="go" onClick={() => void confirm({ title: 'Delete?', body: 'x', danger: true }).then((r) => (result = r))} />
    }
    const { unmount } = await render(
      <FeedbackProvider>
        <Trigger />
      </FeedbackProvider>,
    )
    await click(document.getElementById('go'))
    const cancel = [...document.querySelectorAll('dialog button')].find((b) => b.textContent === 'Cancel')!
    await click(cancel)
    expect(result).toBe(false)
    await unmount()
  })
})

describe('SecretField', () => {
  function Harness({ onValue }: { onValue: (v: string) => void }) {
    const [v, setV] = useState(MASK)
    return (
      <SecretField
        label="API key"
        isSet
        value={v}
        onValue={(x) => {
          setV(x)
          onValue(x)
        }}
      />
    )
  }

  it('never shows the mask as text and treats an emptied box as unchanged', async () => {
    const seen = vi.fn()
    const { container, unmount } = await render(<Harness onValue={seen} />)
    const input = container.querySelector('input')!
    expect(input.value).toBe('')
    expect(input.placeholder).toContain('saved')
    expect(input.type).toBe('password')
    await type(input, 'new-key')
    expect(seen).toHaveBeenLastCalledWith('new-key')
    await type(input, '')
    expect(seen).toHaveBeenLastCalledWith(MASK)
    expect(input.value).toBe('')
    await unmount()
  })
})

describe('Breakable', () => {
  it('adds break opportunities after dots and dashes without changing the text', async () => {
    const { Breakable } = await import('./ui')
    const { container, unmount } = await render(<Breakable text="Show.S01.2160p.WEB-DL-GRP" />)
    expect(container.textContent).toBe('Show.S01.2160p.WEB-DL-GRP')
    expect(container.querySelectorAll('wbr').length).toBe(5)
    await unmount()
  })
})
