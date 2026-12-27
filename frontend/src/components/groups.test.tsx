import { afterEach, describe, expect, it } from 'vitest'
import { render } from '../test/render'
import { GroupAbortedDetail, RunGroups, type RunGroup } from './groups'

afterEach(() => {
  document.body.innerHTML = ''
})

const m = (name: string, result: RunGroup['members'][number]['result'], error: string | null = null) => ({ client_id: 1, hash: name, name, action: 'remove_with_data' as const, delete_data: true, result, error })
const groups: RunGroup[] = [
  { group: 'g-7f3a91c2e4', result: 'ok', cause: null, members: [m('A-XSEED', 'ok'), m('A-GRP', 'ok')] },
  { group: 'g-2b8d04e6f1', result: 'aborted', cause: 'B-XSEED failed: locked', members: [m('B-XSEED', 'failed', 'locked'), m('B-GRP', 'aborted')] },
]

describe('groups in run results and the audit log (SPEC 5.6 X10/X11)', () => {
  it('summarises groups and lists members in order with human results', async () => {
    const { container, unmount } = await render(<RunGroups groups={groups} aborted={1} />)
    expect(container.querySelector('summary')!.textContent).toBe('2 groups of torrents with the same data (1 stopped)')
    const items = [...container.querySelectorAll('.group-members li')].map((li) => li.textContent)
    expect(items).toEqual(['A-XSEED · Remove torrent and data OK', 'A-GRP · Remove torrent and data OK', 'B-XSEED · Remove torrent and data Failed locked', 'B-GRP · Remove torrent and data Stopped'])
    expect(container.textContent).toContain('group g-2b8d04… · B-XSEED failed: locked')
    await unmount()
  })
  it('renders nothing for a run without groups', async () => {
    const { container, unmount } = await render(<RunGroups groups={[]} aborted={0} />)
    expect(container.textContent).toBe('')
    await unmount()
  })
  it('explains a stopped group from the audit details', async () => {
    const details = { group: 'g-2b8d04e6f1', cause: { name: 'B-XSEED', result: 'failed', error: 'locked' }, members: [m('B-XSEED', 'failed', 'locked'), m('B-GRP', 'aborted')] }
    const { container, unmount } = await render(<GroupAbortedDetail details={details} />)
    expect(container.textContent).toContain('B-XSEED failed: locked, so the rest were not attempted')
    expect(container.querySelectorAll('.group-members li')).toHaveLength(2)
    await unmount()
  })
})
